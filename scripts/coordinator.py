"""The coordinator's hands for one loop pass: start, qa, retry, snapshot. Stdlib only.

`step.py` decides; these four subcommands carry the decision out against Orca and record it, so a bot does
not rewrite the same glue. Everything comes by argument, nothing is fixed. State lives in `--state-dir`:
`map.json` (task -> executor, dispatch, worktree, base), `ledger.jsonl` (unless `--ledger`), the specs,
verdicts and `snapshot.json`. Every Orca call goes through `orca()`, so tests inject a fake.

  coordinator.py start    --plan P --state-dir D --task T-1 --executor claude:haiku --attempt 1 --base main
                          --repo SELECTOR [--spec FILE] [--worktree new-top-level] [--panel OUT [--manual FILE]]
  coordinator.py qa       --plan P --state-dir D --task T-1
  coordinator.py retry    --plan P --state-dir D --task T-1 --executors E --base main --repo SELECTOR [--spec FILE]
  coordinator.py snapshot --state-dir D

`--panel OUT` (start, qa, retry) rewrites the panel file after every ledger event those write; `--manual FILE`
adds the tasks you do by hand (panel.py). `qa` needs only map.json and the worktree: it does not need a recorded
worker_done, so a finished worker whose report was lost, or a restarted coordinator, runs it all the same.

Each prints one JSON object with `ok` and a `next` sentence. Exit 0 when ok, 1 when not, 2 on bad input.
"""
import argparse
import json
import os
import subprocess
import sys
import uuid
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ledger  # noqa: E402
import panel  # noqa: E402
import retry as retry_mod  # noqa: E402
import step as step_mod  # noqa: E402
import verify  # noqa: E402


def orca(args):
    """The one place that calls Orca. Returns (exit code, the JSON `result` object or {})."""
    args = [*args, "--json"] if "--json" not in args else list(args)
    p = subprocess.run(["orca", *args], capture_output=True, text=True)
    try:
        data = json.loads(p.stdout)
        data = data.get("result", data) if isinstance(data, dict) else {}
    except ValueError:
        data = {}
    return p.returncode, data


def find(obj, key):
    """First value under `key` anywhere in obj: response shapes move between Orca versions."""
    if isinstance(obj, dict):
        if key in obj:
            return obj[key]
        obj = list(obj.values())
    for v in obj if isinstance(obj, list) else []:
        if (r := find(v, key)) is not None:
            return r
    return None


def _load(p, default=None):
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        if default is None:
            raise
        return default


def _task(plan, tid):
    return next(t for t in plan["tasks"] if t["id"] == tid)


def _checks(task):
    return [c if isinstance(c, str) else c["cmd"] for c in task.get("checks", [])]


def spec_text(plan, task):
    return "\n".join([f"Task {task['id']}: {task.get('title', '')}", "", "Change: " + task["change"],
                      "Acceptance: " + task["acceptance"], "Touch only: " + ", ".join(task["touch_paths"]),
                      "Before you report done, run these from the worktree root; each must exit 0:"]
                     + [f"  {c}" for c in _checks(task)]
                     + ["", "Do not commit or push. Leave no generated files outside the scope: run python with -B "
                        "and delete any __pycache__ before you report."]
                     + (["Do not touch: " + ", ".join(plan["forbidden_resources"]) + "."]
                        if plan.get("forbidden_resources") else []))


def _paths(d):
    j = lambda n: os.path.join(d, n)  # noqa: E731
    return j("map.json"), j("snapshot.json")


def start(plan, state_dir, tid, executor, attempt, base, repo, spec=None, ledger_path=None, kind="new-top-level",
          run=orca):
    ledger_path = ledger_path or os.path.join(state_dir, "ledger.jsonl")
    mpath = _paths(state_dir)[0]
    provider, _, model = executor.partition(":")
    os.makedirs(state_dir, exist_ok=True)
    if not spec:
        spec = os.path.join(state_dir, f"spec-{tid}.md")
        with open(spec, "w", encoding="utf-8") as f:
            f.write(spec_text(plan, _task(plan, tid)) + "\n")
    rid = str(uuid.uuid5(uuid.NAMESPACE_URL, f"{plan['id']}/{tid}/start/{attempt}"))
    rc, r = run(["orchestration", "worker-start", "--spec-file", spec, "--task-title", f"{plan['id']} {tid} (attempt {attempt})",
                 "--agent", provider, "--model", model, "--worktree", kind, "--repo", repo, "--base-branch", base,
                 "--retry-request", rid])
    d = find(r, "dispatchId")
    if rc or not d:
        return {"ok": False, "error": "worker-start failed: read it and run request-show before trying again",
                "request": rid, "orca": r}
    _, shown = run(["orchestration", "worker-show", "--dispatch", d])
    ws = find(shown, "workspace") or find(r, "workspace") or ""
    wt = ws.split("::", 1)[-1]
    if not os.path.isdir(wt):
        return {"ok": False, "dispatch": d, "error": f"worker started but its worktree path was not found ({ws!r}): "
                "find it with `orca worktree list` and record it in map.json by hand"}
    g = lambda ref: subprocess.run(["git", "rev-parse", "-q", "--verify", ref + "^{commit}"], cwd=wt,  # noqa: E731
                                   capture_output=True, text=True).stdout.strip()
    m = _load(mpath, {})
    m[tid] = {"executor": executor, "dispatch": d, "worktree": wt, "base": g(base) or g("HEAD")}
    panel.write_atomic(mpath, m)
    ledger.add(ledger_path, {"task": tid, "event": "started", "executor": executor, "attempt": attempt})
    return {"ok": True, "task": tid, "dispatch": d, "worktree": wt, "base": m[tid]["base"],
            "next": "wait for worker_done (check --wait), then run `coordinator.py qa`"}


def qa(plan, state_dir, tid, ledger_path=None):
    ledger_path = ledger_path or os.path.join(state_dir, "ledger.jsonl")
    m = _load(_paths(state_dir)[0])[tid]
    task = _task(plan, tid)
    v = verify.verify(m["worktree"], task, m["base"], verify.DEFAULT_FORBIDDEN.split(","),
                      set(verify.DEFAULT_ALLOW.split(",")))
    vpath = os.path.join(state_dir, f"verdict-{tid}.json")
    panel.write_atomic(vpath, v)
    if v["passed"] and task.get("risk") == "high":
        ledger.add(ledger_path, {"task": tid, "event": "review_pending"})
        nxt = "high risk: run the read-only review, then `ledger.py add --event accepted` when it passes"
    elif v["passed"]:
        ledger.add(ledger_path, {"task": tid, "event": "accepted"})
        nxt = "accepted: run close_task.py (integrate, end every dispatch, remove the worktree)"
    else:
        ledger.add(ledger_path, {"task": tid, "event": "attempt_end", "executor": m["executor"],
                                 "outcome": "qa_failed", "verdict": v})
        nxt = "failed: run `coordinator.py retry`"
    return {"ok": v["passed"], "task": tid, "verdict": vpath, "failed": [c["name"] for c in v["checks"] if not c["passed"]],
            "next": nxt}


def _end(m, run):
    """Release the old worker (stop it first when it is not settled) and remove its worktree."""
    d = m["dispatch"]
    if run(["orchestration", "worker-release", "--dispatch", d])[0]:
        run(["orchestration", "worker-stop", "--dispatch", d])
        run(["orchestration", "worker-release", "--dispatch", d])
    return run(["worktree", "rm", "--worktree", f"path:{m['worktree']}", "--force", "--delete-branch"])[0]


def retry(plan, cfg, state_dir, tid, base, repo, spec=None, ledger_path=None, cap=None, now=None, run=orca):
    ledger_path = ledger_path or os.path.join(state_dir, "ledger.jsonl")
    now = now or datetime.now(timezone.utc)
    events = ledger.read(ledger_path)
    d = retry_mod.decide(ledger.attempts(events, tid), plan.get("max_attempts"))
    if d["pause"]:
        ledger.add(ledger_path, {"task": tid, "event": "paused", "detail": d["reason"]})
        return {"ok": False, "action": "pause", "reason": d["reason"], "next": "tell the operator; no dispatch"}
    vpath = os.path.join(state_dir, f"verdict-{tid}.json")
    if d["triage"] == "coordinator":
        out = [c["detail"] for c in _load(vpath)["checks"] if not c["passed"]]
        return {"ok": False, "action": "coordinator_fix", "failed": out,
                "next": "delete those generated files in the worktree, then run `coordinator.py qa` again; no dispatch"}
    acts = step_mod.step(plan, cfg, events, cap or step_mod._capacity(None, now), now)
    a = next((x for x in acts if x.get("task") == tid and x["action"] == "start"), None)
    if not a:  # nothing is torn down until a new worker can really start
        return {"ok": False, "action": "none", "step": acts, "next": "nothing can start now; run step.py again later"}
    m = _load(_paths(state_dir)[0])[tid]
    if _end(m, run):
        return {"ok": False, "error": "old worktree could not be removed: nothing was redispatched"}
    if not spec:
        spec = os.path.join(state_dir, f"retry-{tid}.md")
        with open(spec, "w", encoding="utf-8") as f:
            f.write(retry_mod.brief(_task(plan, tid), _load(vpath, {}) or None, a["attempt"],
                                    plan.get("forbidden_resources", []), fresh=True) + "\n")
    return start(plan, state_dir, tid, a["executor"], a["attempt"], base, repo, spec, ledger_path, run=run)


def _text(read):
    """The tail of what the worker said: transcript messages when Orca has them, else whatever came back."""
    msgs = find(read, "messages") or []
    parts = [f"{x.get('role', '')}: {b.get('text', '')}" for x in msgs[-3:] if isinstance(x, dict)
             for b in x.get("blocks", []) if isinstance(b, dict) and b.get("text")]
    return f"{len(msgs)} msgs | " + ("\n".join(parts) if parts else json.dumps(read))[-1500:]


def _questions(mail):
    """Unread question messages anywhere in a `check --peek` result."""
    if isinstance(mail, dict):
        if mail.get("type") == "question":
            return [mail]
        mail = list(mail.values())
    return [q for v in mail if isinstance(v, (dict, list)) for q in _questions(v)] if isinstance(mail, list) else []


def snapshot(state_dir, ledger_path=None, run=orca):
    ledger_path = ledger_path or os.path.join(state_dir, "ledger.jsonl")
    mpath, spath = _paths(state_dir)
    m, snap = _load(mpath, {}), []
    qs = _questions(run(["orchestration", "check", "--peek", "--types", "question", "--full"])[1])
    for tid in ledger.state(ledger.read(ledger_path))["active"]:
        d = m[tid]["dispatch"]
        show, read = run(["orchestration", "worker-show", "--dispatch", d])[1], run(
            ["orchestration", "worker-read", "--dispatch", d, "--limit", "200"])[1]
        if show.get("state") == "succeeded":  # finished: it waits for qa, which is not a stall
            continue
        ended = show.get("liveness") == "exited" or show.get("state") == "failed"
        # agentWait is the documented field; waitingOnHuman is a string ("unknown") when Orca could not tell
        wait = show.get("waitingOnHuman") is True or bool((show.get("observation") or {}).get("agentWait"))
        item = {"task": tid, "dispatch": d, "executor": m[tid]["executor"], "state": "exited" if ended else "running",
                "output": _text(read), "agent_wait": wait, "terminal": show.get("terminal"),
                "no_output": not find(read, "messages")}  # no transcript yet: monitor.py checks the output never moved
        q = next((x for x in qs if find(x, "dispatchId") == d or (show.get("terminal") and x.get("from") == show["terminal"])), None)
        if q:
            item["question"] = {"id": q["id"], "text": q.get("body") or q.get("subject", "")}
        snap.append(item)
    panel.write_atomic(spath, snap)
    return {"ok": True, "snapshot": spath, "tasks": [s["task"] for s in snap],
            "next": "run `monitor.py tick` on it and carry out each action"}


def main(argv=None):
    ap = argparse.ArgumentParser(prog="coordinator")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("start", "qa", "retry", "snapshot"):
        p = sub.add_parser(name)
        p.add_argument("--state-dir", required=True)
        p.add_argument("--ledger", help="default: <state-dir>/ledger.jsonl")
        if name != "snapshot":
            p.add_argument("--plan", required=True)
            p.add_argument("--task", required=True)
            p.add_argument("--panel", help="rewrite this panel file after every ledger event")
            p.add_argument("--manual", help="panel: file of manual tasks")
        if name in ("start", "retry"):
            p.add_argument("--base", required=True, help="branch the new worktree starts from")
            p.add_argument("--repo", required=True, help="Orca repo selector, such as id:<id> or path:<path>")
            p.add_argument("--spec", help="spec file; default is generated from the plan (start) or the retry brief")
        if name == "start":
            p.add_argument("--executor", required=True, help="provider:model")
            p.add_argument("--attempt", type=int, required=True)
            p.add_argument("--worktree", default="new-top-level")
        if name == "retry":
            p.add_argument("--executors", required=True)
    a = ap.parse_args(argv)
    try:
        if a.cmd == "snapshot":
            r = snapshot(a.state_dir, a.ledger)
        else:
            plan = _load(a.plan)
            _task(plan, a.task)
            if a.panel:
                ledger.on_add = ledger.panel_hook(a.plan, a.ledger or os.path.join(a.state_dir, "ledger.jsonl"),
                                                  a.panel, a.manual)
            r = {"start": lambda: start(plan, a.state_dir, a.task, a.executor, a.attempt, a.base, a.repo, a.spec,
                                        a.ledger, a.worktree),
                 "qa": lambda: qa(plan, a.state_dir, a.task, a.ledger),
                 "retry": lambda: retry(plan, _load(a.executors), a.state_dir, a.task, a.base, a.repo, a.spec,
                                        a.ledger)}[a.cmd]()
    except (OSError, ValueError, KeyError, TypeError, StopIteration) as ex:
        print(f"error: {ex!r}", file=sys.stderr)
        return 2
    print(json.dumps(r, indent=2))
    return 0 if r["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
