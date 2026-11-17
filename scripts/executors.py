"""Discover installed executors and propose a cheap -> strong ladder.

Model lists come from the CLIs at run time, never from this repo. Tiers are a
proposal the operator confirms (a substring heuristic on the id), not CLI data.
Stdlib only. Usage: python3 scripts/executors.py discover|propose [--allowed ID,ID]
"""
import argparse
import json
import re
import subprocess
import sys

try:
    from scripts import schema
except ImportError:  # run as a script
    import schema

# claude has no list-models command: these are its documented CLI aliases.
# The operator may add full model ids by hand in the executors config.
CLAUDE_ALIASES = ("opus", "sonnet", "haiku")

TIER_ORDER = ("cheap", "standard", "strong")
MAX_COMPLEXITY = {"cheap": "low", "standard": "medium", "strong": "high"}
CAPABILITIES = ["code", "docs", "review"]
_INVISIBLE = re.compile("[​‌‍⁠﻿]")


def subprocess_runner(argv):
    try:
        p = subprocess.run(argv, capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return 127, ""
    return p.returncode, p.stdout


def tier_of(executor_id):
    s = executor_id.lower()
    if any(k in s for k in ("opus", "fable", "xhigh", "max")):  # strong first: "opus-...-low" is still strong
        return "strong"
    if any(k in s for k in ("haiku", "low", "composer")):
        return "cheap"
    return "standard"


def _entry(eid):
    t = tier_of(eid)
    return {"id": eid, "tier": t, "max_complexity": MAX_COMPLEXITY[t],
            "capabilities": list(CAPABILITIES), "blocked_until": None}


def parse_cursor_models(text):
    ids = []
    for line in _INVISIBLE.sub("", text).splitlines():
        if " - " in line:  # header and blank lines have no separator
            mid = line.split(" - ", 1)[0].strip()
            if mid:
                ids.append(f"cursor:{mid}")
    return ids


def discover(run=subprocess_runner):
    ids = []
    if run(["claude", "--version"])[0] == 0:
        ids += [f"claude:{a}" for a in CLAUDE_ALIASES]
    code, out = run(["cursor-agent", "--list-models"])
    if code == 0:
        ids += parse_cursor_models(out)
    return [_entry(i) for i in ids]


def propose_ladder(found, allowed=()):
    ex = [e for e in found if not allowed or e["id"] in allowed]
    ex.sort(key=lambda e: TIER_ORDER.index(e["tier"]))  # stable within a tier
    cfg = {"executors": ex, "ladder": [e["id"] for e in ex], "allowed_models": list(allowed)}
    errs = [] if ex else ["no executors discovered or allowed"]
    errs += schema.validate_executors(cfg) if ex else []
    if errs:
        raise ValueError("; ".join(errs))
    return cfg


def main(argv=None, run=subprocess_runner):
    ap = argparse.ArgumentParser(prog="executors")
    ap.add_argument("cmd", choices=("discover", "propose"))
    ap.add_argument("--allowed", default="")
    a = ap.parse_args(argv)
    found = discover(run)
    allowed = [x for x in a.allowed.split(",") if x]
    try:
        out = found if a.cmd == "discover" else propose_ladder(found, allowed)
    except ValueError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    print(json.dumps(out, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
