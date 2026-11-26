"""Write the panel's situation file from the plan and the ledger. Stdlib only; never calls Orca.

  python3 scripts/panel.py --plan plan.json --ledger L --out panel.json [--notes notes.json] [--title TEXT]

Output {key, title, tasks: [{id, title, status, note, wave}]}. status is pending | running | done |
attention (paused). wave is the task's depth in the dependency graph, from 1. notes.json maps task id to a
short text. The file is replaced atomically, so a reader never sees half of it. (`status.py` prints text
for a person; this is the file for a dashboard.)
"""
import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ledger  # noqa: E402


def build(plan, st, notes=None, title=None):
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

    return {"key": plan["id"], "title": title or plan["title"],
            "tasks": [{"id": i, "title": t["title"], "status": status(i), "note": notes.get(i, ""),
                       "wave": str(wave(i))} for i, t in by_id.items()]}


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
    a = ap.parse_args(argv)
    try:
        out = build(_load(a.plan), ledger.state(ledger.read(a.ledger)), _load(a.notes) if a.notes else None, a.title)
        write_atomic(a.out, out)
    except (OSError, ValueError, KeyError, RecursionError) as ex:
        print(f"error: {ex!r}", file=sys.stderr)
        return 2
    print(json.dumps({t["id"]: t["status"] for t in out["tasks"]}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
