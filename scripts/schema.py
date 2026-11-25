"""Validators for plan and executors config. Stdlib only; each returns a list of error strings.

Usage: python3 scripts/schema.py plan FILE | executors FILE
"""
import argparse
import datetime
import json
import sys

LEVELS = ("low", "medium", "high")
TIERS = ("cheap", "standard", "strong")
PROVIDERS = ("claude", "cursor")
TASK_FIELDS = ("id", "title", "change", "acceptance", "touch_paths", "deps",
               "checks", "complexity", "risk", "executor_hint")
LISTS = ("touch_paths", "deps")


def _executor_id_error(v):
    p, _, m = v.partition(":") if isinstance(v, str) else ("", "", "")
    return None if p in PROVIDERS and m else f"invalid executor id {v!r} (use <claude|cursor>:<model>)"


def _cmd_ok(v):
    return isinstance(v, str) and bool(v.strip())


def valid_check(c):
    """A check is a command string or {"cmd", "name"?, "required"?}."""
    if isinstance(c, str):
        return _cmd_ok(c)
    return (isinstance(c, dict) and _cmd_ok(c.get("cmd"))
            and ("name" not in c or _cmd_ok(c["name"]))
            and ("required" not in c or isinstance(c["required"], bool)))


def _minutes_error(owner, v):
    ok = isinstance(v, int) and not isinstance(v, bool) and v >= 1
    return None if ok else f"{owner}: monitor_minutes must be a whole number of minutes, 1 or more"


def validate_plan(plan):
    errs = []
    if not isinstance(plan, dict):
        return ["plan must be an object"]
    for k in ("id", "title"):
        if not isinstance(plan.get(k), str) or not plan[k]:
            errs.append(f"plan.{k} must be a non-empty string")
    mp = plan.get("max_parallel", "auto")
    if mp != "auto" and not (isinstance(mp, int) and not isinstance(mp, bool) and mp >= 1):
        errs.append('plan.max_parallel must be "auto" or a whole number, 1 or more')
    if "monitor_minutes" in plan:
        e = _minutes_error("plan", plan["monitor_minutes"])
        if e:
            errs.append(e)
    ma = plan.get("max_attempts")
    if "max_attempts" in plan and not (isinstance(ma, int) and not isinstance(ma, bool) and ma >= 1):
        errs.append("plan.max_attempts must be a whole number, 1 or more (a last-resort pause; none by default)")
    fr = plan.get("forbidden_resources", [])
    if not (isinstance(fr, list) and all(isinstance(x, str) and x for x in fr)):
        errs.append("plan.forbidden_resources must be a list of non-empty strings")
    tasks = plan.get("tasks")
    if not isinstance(tasks, list) or not tasks:
        return errs + ["plan.tasks must be a non-empty list"]
    ids = {}
    for i, t in enumerate(tasks):
        if not isinstance(t, dict):
            errs.append(f"tasks[{i}] must be an object")
            continue
        tid = t.get("id", f"#{i}")
        if not isinstance(tid, str):
            errs.append(f"tasks[{i}]: id must be a string")
            continue
        for f in TASK_FIELDS:
            if f not in t:
                errs.append(f"{tid}: missing field {f}")
        if "monitor_minutes" in t:
            e = _minutes_error(tid, t["monitor_minutes"])
            if e:
                errs.append(e)
        for flag in ("exclusive", "end_to_end"):
            if flag in t and not isinstance(t[flag], bool):
                errs.append(f"{tid}: {flag} must be true or false")
        for f in LISTS:
            if f in t and not (isinstance(t[f], list) and all(isinstance(x, str) for x in t[f])):
                errs.append(f"{tid}: {f} must be a list of strings")
        if "checks" in t:
            if not isinstance(t["checks"], list):
                errs.append(f"{tid}: checks must be a list")
            else:
                errs += [f"{tid}: checks[{j}] must be a non-empty command string or an object with a non-empty cmd"
                         for j, c in enumerate(t["checks"]) if not valid_check(c)]
        for f in ("complexity", "risk"):
            if f in t and t[f] not in LEVELS:
                errs.append(f"{tid}: {f} must be one of {'|'.join(LEVELS)}")
        if "executor_hint" in t and t["executor_hint"] is not None:
            e = _executor_id_error(t["executor_hint"])
            if e:
                errs.append(f"{tid}: {e}")
        if tid in ids:
            errs.append(f"duplicate task id {tid}")
        ids[tid] = t
    deps = {}
    for tid, t in ids.items():
        d = t.get("deps") if isinstance(t.get("deps"), list) else []
        for x in d:
            if not isinstance(x, str):
                errs.append(f"{tid}: dep entries must be strings, got {x!r}")
            elif x not in ids:
                errs.append(f"{tid}: unknown dep {x}")
        deps[tid] = [x for x in d if isinstance(x, str) and x in ids]
    # transitive closure via DFS; a task reaching itself is a cycle
    reach, cyc = {}, False

    def walk(n, seen):
        for x in deps[n]:
            if x not in seen:
                seen.add(x)
                walk(x, seen)
        return seen

    for n in deps:
        reach[n] = walk(n, set())
        if n in reach[n]:
            cyc = True
    if cyc:
        errs.append("dependency cycle among: " + ", ".join(n for n in deps if n in reach[n]))
        return errs
    for tid, t in ids.items():  # the end-to-end task proves the whole: it must wait for every other task
        missing = sorted(set(ids) - {tid} - reach[tid])
        if t.get("end_to_end") is True and missing:
            errs.append(f"{tid}: end_to_end must depend, directly or not, on every other task (missing: {', '.join(missing)})")
    order = list(ids)
    for i, a in enumerate(order):
        for b in order[i + 1:]:
            if a in reach[b] or b in reach[a]:
                continue
            pa, pb = ids[a].get("touch_paths"), ids[b].get("touch_paths")
            if isinstance(pa, list) and isinstance(pb, list):
                common = sorted(set(pa) & set(pb))
                if common:
                    errs.append(f"touch_paths overlap between independent tasks {a} and {b}: {', '.join(common)}")
    return errs


def plan_warnings(plan):
    """Advice that does not make a plan invalid. A green QA per task does not prove the assembled system."""
    tasks = plan.get("tasks") if isinstance(plan, dict) else None
    if isinstance(tasks, list) and len(tasks) >= 5 and not any(isinstance(t, dict) and t.get("end_to_end") is True
                                                               for t in tasks):
        return ["plan has 5 or more tasks and none is marked end_to_end: add a final task that exercises the "
                "assembled system through its real path (see plan-format.md)"]
    return []


def validate_executors(cfg):
    errs = []
    if not isinstance(cfg, dict):
        return ["config must be an object"]
    ex = cfg.get("executors")
    if not isinstance(ex, list) or not ex:
        return ["executors must be a non-empty list"]
    defined = set()
    for i, e in enumerate(ex):
        if not isinstance(e, dict):
            errs.append(f"executors[{i}] must be an object")
            continue
        eid = e.get("id")
        bad = _executor_id_error(eid)
        if bad:
            errs.append(bad)
        elif eid in defined:
            errs.append(f"duplicate executor id {eid}")
        else:
            defined.add(eid)
        if e.get("tier") not in TIERS:
            errs.append(f"{eid}: tier must be one of {'|'.join(TIERS)}")
        if e.get("max_complexity") not in LEVELS:
            errs.append(f"{eid}: max_complexity must be one of {'|'.join(LEVELS)}")
        c = e.get("capabilities")
        if not (isinstance(c, list) and all(isinstance(x, str) for x in c)):
            errs.append(f"{eid}: capabilities must be a list of strings")
        b = e.get("blocked_until")
        if b is not None:
            try:
                datetime.date.fromisoformat(b)
            except (TypeError, ValueError):
                errs.append(f"{eid}: blocked_until must be an ISO date or null")
    lad = cfg.get("ladder")
    if not isinstance(lad, list):
        errs.append("ladder must be a list of executor ids")
    else:
        errs += [f"ladder entries must be strings, got {x!r}" for x in lad if not isinstance(x, str)]
        errs += [f"ladder references undefined executor {x}" for x in lad if isinstance(x, str) and x not in defined]
    if not isinstance(cfg.get("allowed_models"), list):
        errs.append("allowed_models must be a list")
    return errs


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="schema", description="Validate a plan or an executors config.")
    ap.add_argument("kind", choices=("plan", "executors"))
    ap.add_argument("file")
    a = ap.parse_args(argv)
    try:
        with open(a.file, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):  # ValueError covers bad JSON and bad UTF-8
        print("error: cannot read the file as JSON", file=sys.stderr)
        return 2
    errs = (validate_plan if a.kind == "plan" else validate_executors)(data)
    if a.kind == "plan" and not errs:
        for w in plan_warnings(data):
            print("warning: " + w, file=sys.stderr)
    print("\n".join(errs) if errs else "ok")
    return 1 if errs else 0


if __name__ == "__main__":
    sys.exit(main())
