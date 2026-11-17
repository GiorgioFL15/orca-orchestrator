"""A stub `orca` CLI for tests. Stdlib only.

FakeOrca(dir) writes an `orca` executable into dir. Each call appends its argv to dir/calls.jsonl and gets
canned JSON in Orca's envelope ({"ok": true, "result": ...}) for the `orca orchestration` commands the
skill uses; state lives in dir/state.json. Result shapes are simplified. worker-start creates a real git
worktree so scripts/verify.py has something to check. finish() plays a worker reporting worker_done:
succeeded, failed, or failed with refusal text (such as a usage limit) in its output.
"""
import json
import os
import shlex
import subprocess
import sys


def _load(d):
    with open(os.path.join(d, "state.json"), encoding="utf-8") as f:
        return json.load(f)


def _save(d, s):
    with open(os.path.join(d, "state.json"), "w", encoding="utf-8") as f:
        json.dump(s, f)


def _new(s, kind):
    s["n"] += 1
    return f"{kind}_{s['n']}"


def _flags(args):
    o, i = {}, 0
    while i < len(args):
        has_value = i + 1 < len(args) and not args[i + 1].startswith("--")
        o[args[i]] = args[i + 1] if has_value else True
        i += 2 if has_value else 1
    return o


def _ready(s, t):
    gates = [g for g in s["gates"].values() if g["taskId"] == t["id"]]
    # as observed in Orca: a resolved gate releases its task even when a dependency is not completed
    return t["status"] in ("pending", "ready") and (
        all(g["status"] == "resolved" for g in gates) if gates
        else all(s["tasks"][d]["status"] == "completed" for d in t["deps"]))


def _handle(d, s, cmd, o):
    if cmd == "run-create":
        return {"run": {"id": "run_1", "objective": o["--objective"]}}
    if cmd == "task-create":
        t = {"id": _new(s, "task"), "title": o["--task-title"], "deps": json.loads(o.get("--deps", "[]")),
             "status": "pending"}
        s["tasks"][t["id"]] = t
        return {"task": t}
    if cmd == "task-list":
        return {"tasks": [t for t in s["tasks"].values() if not o.get("--ready") or _ready(s, t)]}
    if cmd == "task-update":
        t = s["tasks"][o["--id"]]
        t.update(status=o["--status"], result=o.get("--result"))
        return {"task": t}
    if cmd == "gate-create":
        g = {"id": _new(s, "gate"), "taskId": o["--task"], "question": o["--question"], "status": "pending"}
        s["gates"][g["id"]] = g
        return {"gate": g}
    if cmd == "gate-resolve":
        g = s["gates"][o["--id"]]
        g.update(status="resolved", resolution=o["--resolution"])
        return {"gate": g}
    if cmd == "worker-start":
        did = _new(s, "dispatch")
        path = os.path.join(d, "worktrees", did)
        subprocess.run(["git", "-C", o["--repo"], "worktree", "add", "-q", "-b", "orca/" + did, path,
                        o["--base-branch"]], check=True, capture_output=True)
        s["workers"][did] = {"dispatchId": did, "taskId": o["--task"], "agent": o["--agent"],
                             "model": o["--model"], "worktreePath": path, "terminalState": "running", "output": ""}
        s["tasks"][o["--task"]]["status"] = "dispatched"
        return {"dispatchId": did, "state": "ready", "worktreePath": path}
    if cmd == "worker-list":
        return {"workers": list(s["workers"].values())}
    if cmd == "worker-read":
        return {"dispatchId": o["--dispatch"], "output": s["workers"][o["--dispatch"]]["output"]}
    if cmd == "worker-release":
        s["workers"][o["--dispatch"]]["terminalState"] = "released"
        return {"dispatchId": o["--dispatch"], "released": True}
    if cmd == "check":
        types = str(o.get("--types", "")).split(",")
        got = [m for m in s["mailbox"] if "--types" not in o or m["type"] in types]
        s["mailbox"] = [m for m in s["mailbox"] if m not in got]
        return {"messages": got}
    if cmd == "request-show":
        r = o["--request"]
        return {"request": r, "status": "completed" if r in s["requests"] else "absent"}
    return None


def _refuse(msg):
    print(json.dumps({"ok": False, "error": {"code": "refused", "message": msg}}))
    return 1


def main(argv):
    d = os.environ["FAKE_ORCA_DIR"]
    with open(os.path.join(d, "calls.jsonl"), "a", encoding="utf-8") as f:
        f.write(json.dumps(argv) + "\n")
    s, o = _load(d), _flags(argv[2:])
    try:
        res = _handle(d, s, argv[1], o) if argv[:1] == ["orchestration"] and len(argv) > 1 else None
    except KeyError as e:
        return _refuse(f"not found: {e}")
    if res is None:
        return _refuse("unsupported: " + " ".join(argv[:2]))
    if isinstance(o.get("--retry-request"), str):
        s["requests"][o["--retry-request"]] = argv[1]
    _save(d, s)
    print(json.dumps({"ok": True, "result": res}))
    return 0


class FakeOrca:
    def __init__(self, dirpath):
        os.makedirs(dirpath, exist_ok=True)
        self.dir, self.exe = dirpath, os.path.join(dirpath, "orca")
        q = [shlex.quote(x) for x in (dirpath, sys.executable, os.path.abspath(__file__))]
        with open(self.exe, "w", encoding="utf-8") as f:
            f.write(f'#!/bin/sh\nFAKE_ORCA_DIR={q[0]} exec {q[1]} {q[2]} "$@"\n')
        os.chmod(self.exe, 0o755)
        _save(dirpath, {"n": 0, "tasks": {}, "gates": {}, "workers": {}, "mailbox": [], "requests": {}})

    def state(self):
        return _load(self.dir)

    def calls(self):
        """Every argv the stub received, in order (without the executable name)."""
        p = os.path.join(self.dir, "calls.jsonl")
        if not os.path.exists(p):
            return []
        with open(p, encoding="utf-8") as f:
            return [json.loads(line) for line in f]

    def finish(self, dispatch_id, outcome="succeeded", output=""):
        """The worker reports worker_done. Orca then shows its task completed (or failed)."""
        s = _load(self.dir)
        w = s["workers"][dispatch_id]
        w["output"] = output
        s["tasks"][w["taskId"]]["status"] = "completed" if outcome == "succeeded" else "failed"
        s["mailbox"].append({"id": _new(s, "msg"), "type": "worker_done",
                             "payload": {"dispatchId": dispatch_id, "taskId": w["taskId"], "outcome": outcome}})
        _save(self.dir, s)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
