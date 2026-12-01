"""Write the panel's situation file from the plan and the ledger. Stdlib only; never calls Orca.

  python3 scripts/panel.py --plan plan.json --ledger L --out panel.json [--notes notes.json] [--title TEXT]
         [--manual manual.json]

Output {key, title, waiting_on_operator: [ids], tasks: [{id, title, status, note, wave, since,
waiting_on_operator}]}. status is pending | running | done | attention (paused or escalated). wave is the
task's depth in the dependency graph, from 1. `since` is when the task first appeared in the ledger ("" if it
has not). notes.json maps task id to a short text. manual.json is a list of tasks the coordinator does by
hand, same shape (id and title needed; status defaults to running, wave to "1"), added after the plan's.
`ledger.py add --panel` calls `refresh` after every event. Fields are only ever added to this output. The file is replaced atomically, so a reader never sees half of it. (`status.py` prints text
for a person; this is the file for a dashboard.)
"""
import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ledger  # noqa: E402


def build(plan, st, notes=None, title=None, events=(), waiting=(), manual=()):
    notes, by_id, waves = notes or {}, {t["id"]: t for t in plan["tasks"]}, {}

    def wave(i):
        if i not in waves:
            waves[i] = 1 + max((wave(d) for d in by_id[i].get("deps", [])), default=0)
        return waves[i]

    def status(i):
        if i in st["accepted"]:
            return "done"
        if i in st["paused"]:
            return "attention"
        return "running" if i in st["active"] else "pending"

    since = {}
    for ev in events:
        since.setdefault(ev["task"], ev["ts"])
    waiting = set(waiting)
    tasks = [{"id": i, "title": t["title"], "status": "attention" if i in waiting else status(i),
              "note": notes.get(i, ""), "wave": str(wave(i)), "since": since.get(i, ""),
              "waiting_on_operator": i in waiting} for i, t in by_id.items()]
    tasks += [{"note": "", "wave": "1", "since": "", "waiting_on_operator": False, **m,
               "status": m.get("status", "running")} for m in manual]
    return {"key": plan["id"], "title": title or plan["title"],
            "waiting_on_operator": [t["id"] for t in tasks if t["waiting_on_operator"]], "tasks": tasks}


def refresh(plan_path, ledger_path, out, manual_path=None, notes_path=None, title=None):
    events = ledger.read(ledger_path)
    write_atomic(out, build(_load(plan_path), ledger.state(events), _load(notes_path) if notes_path else None, title,
                            events, ledger.waiting(events), _load(manual_path) if manual_path else ()))


def write_atomic(path, data):
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    os.replace(tmp, path)


def _load(p):
    with open(p, encoding="utf-8") as f:
        return json.load(f)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="panel")
    for n in ("plan", "ledger", "out"):
        ap.add_argument(f"--{n}", required=True)
    ap.add_argument("--notes")
    ap.add_argument("--title")
    ap.add_argument("--manual")
    a = ap.parse_args(argv)
    try:
        refresh(a.plan, a.ledger, a.out, a.manual, a.notes, a.title)
        out = _load(a.out)
    except (OSError, ValueError, KeyError, RecursionError) as ex:
        print(f"error: {ex!r}", file=sys.stderr)
        return 2
    print(json.dumps({t["id"]: t["status"] for t in out["tasks"]}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
