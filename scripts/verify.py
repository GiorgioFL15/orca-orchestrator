"""QA that does not trust the worker: git integrity, scope, secret scan, task checks. Stdlib only."""
import argparse
import fnmatch
import json
import os
import signal
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from patterns import RULES, find_secrets, redact  # noqa: E402
from pick import paths_overlap  # noqa: E402
from schema import valid_check  # noqa: E402

SCAN_CHUNK, SCAN_OVERLAP = 1 << 16, 512  # a long line is read in pieces; the overlap keeps a match across a cut
SCAN_MAX = 512 << 20  # a larger untracked file fails the secret scan instead of stalling it
GIT_META = (".gitignore", ".gitattributes")  # compared lowercased: git reads .GitIgnore on a case-insensitive disk
# tools that drop a self-ignoring "*" .gitignore in their own cache directory
CACHE_DIRS = {".pytest_cache", ".mypy_cache", ".venv", "venv", ".ruff_cache"}
INVALID_CHECK = "invalid check: use a non-empty command string or an object with a non-empty cmd"
INVALID_TOUCH = "touch_paths must be a list of non-empty strings"
DEFAULT_FORBIDDEN = ".git/,.env,.env.*"  # a name without "/" also matches the file name at any depth
DEFAULT_ALLOW = ".env.example,.env.sample,.env.template"  # scaffold files, never real env
SCOPE_RULE = "rule: only the plan's touch_paths may change; remove these files, or ask the coordinator to widen the plan"
# a worker can change the worktree's git config: no hook, untracked cache, replace ref or index write of theirs
GIT_SAFE = ("-c", "core.fsmonitor=false", "-c", "core.untrackedCache=false")
GIT_ENV = {"GIT_NO_REPLACE_OBJECTS": "1", "GIT_OPTIONAL_LOCKS": "0"}


def _git(wt, *args):
    p = subprocess.run(["git", "-c", "core.quotepath=off", *GIT_SAFE, *args], cwd=wt, capture_output=True,
                       env={**os.environ, **GIT_ENV})
    if p.returncode:
        raise RuntimeError(f"git {args[0]} failed: {p.stderr.decode(errors='replace').strip()}")
    return p.stdout


def _split(out):
    return out.decode("utf-8", "surrogateescape").split("\0")


def _untracked(wt):
    toks = _split(_git(wt, "status", "--porcelain=v1", "-z", "-uall"))
    paths, i = [], 0
    while i < len(toks) and toks[i]:
        st, path = toks[i][:2], toks[i][3:]
        i += 2 if st[0] in "RC" else 1  # rename/copy carries a second path token
        if st == "??":
            paths.append(path)
    return paths


def changed_paths(wt, base):
    toks, out, i = _split(_git(wt, "diff", "-z", "--name-status", "-M", "--no-ext-diff", "--no-textconv", base, "--")), set(), 0
    while i < len(toks) and toks[i]:
        n = 2 if toks[i][0] in "RC" else 1
        out.update(toks[i + 1:i + 1 + n])
        i += 1 + n
    return out | set(_untracked(wt))


def added_lines(wt, base):
    """Yield (path, lineno, text) for every added line, tracked diff plus untracked files."""
    path, header = None, False
    # headers are only valid between "diff --git" and the first "@@"; inside a hunk every line is content
    # --text: a "-diff" attribute must not turn an edit into "Binary files differ"
    # explicit prefixes: a configured diff.dstPrefix of "/dev/null/" must not read as a deleted file
    for line in _git(wt, "diff", "-U0", "--text", "--src-prefix=a/", "--dst-prefix=b/", "--no-color", "--no-ext-diff",
                     "--no-textconv", base, "--").decode("utf-8", "replace").split("\n"):
        if line.startswith("diff --git "):
            path, header = None, True
        elif header and line.startswith("+++ "):
            path = None if line[4:].startswith("/dev/null") else line[6:].split("\t")[0]
        elif line.startswith("@@") and path:
            header = False
            n = int(line.split("+")[1].split(" ")[0].split(",")[0])
        elif not header and path and line.startswith("+"):
            yield path, n, line[1:]
            n += 1
    for rel in _untracked(wt):
        full = os.path.join(wt, rel)
        if os.path.islink(full) or not os.path.isfile(full):
            continue
        if os.path.getsize(full) > SCAN_MAX:
            raise RuntimeError(f"untracked file over {SCAN_MAX >> 20} MiB, not scanned: {rel}")
        for n, text in _file_lines(full):
            yield rel, n, text


def _file_lines(full):
    """Yield (lineno, text) in bounded pieces, any size or content: secrets are ASCII."""
    with open(full, "rb") as f:
        n, tail = 1, b""
        while piece := f.readline(SCAN_CHUNK):
            yield n, (tail + piece).decode("utf-8", "replace")
            n, tail = (n + 1, b"") if piece.endswith(b"\n") else (n, piece[-SCAN_OVERLAP:])


def _cache_gitignore(wt, rel):
    """A tool cache's own "*" .gitignore, directly inside a directory with an allowlisted name."""
    if os.path.basename(rel) != ".gitignore" or os.path.basename(os.path.dirname(rel)) not in CACHE_DIRS:
        return False
    try:
        with open(os.path.join(wt, rel), encoding="utf-8") as f:
            return [x.strip() for x in f if x.strip() and not x.lstrip().startswith("#")] == ["*"]
    except (OSError, UnicodeDecodeError):
        return False


def _check_git_integrity(wt, base):
    ahead = int(_git(wt, "rev-list", "--count", f"{base}..HEAD").strip() or 0)
    branch = _git(wt, "rev-parse", "--abbrev-ref", "HEAD").decode().strip()
    # assume-unchanged (lowercase tag) and skip-worktree (S) hide a tracked edit from diff and status
    hidden = [t[2:] for t in _split(_git(wt, "ls-files", "-v", "-z")) if t and (t[0].islower() or t[0] == "S")]
    # a new ignore or attributes file can hide files from status or edits from the diff; ignored ones count too.
    # --directory: a folder already ignored as a whole (node_modules/) is one entry, not the files packages ship
    ignored = _split(_git(wt, "ls-files", "-z", "--others", "--ignored", "--exclude-standard", "--directory", "--",
                          *(f":(icase)*{m}" for m in GIT_META)))
    meta = sorted(p for p in changed_paths(wt, base) | set(ignored)
                  if os.path.basename(p).lower() in GIT_META and not _cache_gitignore(wt, p))
    bad = (([f"{ahead} commit(s) beyond base"] if ahead else [])
           + ([f"on branch {branch}"] if branch in ("main", "master") else [])
           + ([f"assume-unchanged or skip-worktree: {', '.join(hidden)}"] if hidden else [])
           + ([f"ignore or attributes file added or changed: {', '.join(meta)}"] if meta else []))
    return not bad, redact("; ".join(bad)) or "ok"


def _in_touch(path, touch):
    """One-directional: the changed path is the touch path, matched by it as a glob, or under it as a folder.

    Only a touch path without * or ? is a folder: a directory literally named "*.md" is not in "*.md".
    Brackets stay allowed in folder names such as "app/[id]/".
    """
    t = touch.rstrip("/")
    return path == t or fnmatch.fnmatchcase(path, t) or (path.startswith(t + "/") and not any(c in t for c in "*?"))


def _is_forbidden(path, forbidden, allow):
    name = os.path.basename(path)
    if name in allow and not path.startswith(".git/"):
        return False
    return any(paths_overlap(path, f) or ("/" not in f.rstrip("/") and fnmatch.fnmatchcase(name, f)) for f in forbidden)


def _check_scope(wt, base, touch, forbidden, allow=()):
    if not isinstance(touch, list) or not all(isinstance(t, str) and t for t in touch):
        return False, INVALID_TOUCH
    bad = sorted(p for p in changed_paths(wt, base)
                 if not any(_in_touch(p, t) for t in touch) or _is_forbidden(p, forbidden, allow))
    return not bad, redact(f"out of scope: {', '.join(bad)} ({SCOPE_RULE})") if bad else "ok"


def _check_secrets(wt, base):
    found = [(p, n, names) for p, n, t in added_lines(wt, base) if (names := find_secrets(t))]
    if not found:
        return True, "ok"
    hits = sorted({f"{p}:{n} ({', '.join(names)})" for p, n, names in found})
    rules = sorted({name for _, _, names in found for name in names})
    return False, redact("secrets found: " + "; ".join(hits)
                         + " (rule: " + "; ".join(f"{r} is {RULES[r]}" for r in rules) + ")")


def _run_check(wt, c):
    # no .pyc: a check must not leave untracked files that fail the next verify of the same worktree
    p = subprocess.Popen(["/bin/sh", "-c", c["cmd"]], cwd=wt, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE, start_new_session=True,
                         env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})
    try:
        out, err = p.communicate(timeout=c.get("timeout_s", 300))
    except subprocess.TimeoutExpired:
        os.killpg(p.pid, signal.SIGKILL)  # the whole group, not just /bin/sh
        p.communicate()
        return False, "timeout"
    tail = redact(out.decode("utf-8", "replace") + err.decode("utf-8", "replace"))[-400:].strip()
    return p.returncode == 0, "ok" if p.returncode == 0 else f"exit {p.returncode}: {tail}"


def verify(worktree, task, base_ref, forbidden, allow=()):
    steps = [("git_integrity", True, lambda: _check_git_integrity(worktree, base_ref)),
             ("scope", True, lambda: _check_scope(worktree, base_ref, task["touch_paths"], forbidden, allow)),
             ("secret_scan", True, lambda: _check_secrets(worktree, base_ref))]
    raw = task.get("checks", [])
    for i, c in enumerate(raw if isinstance(raw, list) else [raw]):
        if not valid_check(c):  # a malformed check fails the task, it never crashes or passes
            steps.append((f"checks[{i}]", True, lambda: (False, INVALID_CHECK)))
            continue
        c = {"name": c, "cmd": c, "required": True} if isinstance(c, str) else {**c, "name": c.get("name") or c["cmd"]}
        steps.append((c["name"], c.get("required", True), lambda c=c: _run_check(worktree, c)))
    checks, passed = [], True
    for name, required, fn in steps:
        try:
            ok, detail = fn()
        except Exception as e:  # a verifier that cannot verify must fail, never pass
            ok, detail = False, redact(f"error: {e}")
        checks.append({"name": name, "passed": ok, "detail": detail})
        passed = passed and (ok or not required)
    return {"passed": passed, "checks": checks}


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--worktree", required=True)
    ap.add_argument("--task", required=True)
    ap.add_argument("--base", required=True)
    ap.add_argument("--forbidden", default=DEFAULT_FORBIDDEN)
    ap.add_argument("--allow", default=DEFAULT_ALLOW, help="file names exempt from --forbidden")
    a = ap.parse_args(argv)
    with open(a.task) as f:
        task = json.load(f)
    r = verify(a.worktree, task, a.base, [x for x in a.forbidden.split(",") if x],
               {x for x in a.allow.split(",") if x})
    print(json.dumps(r, indent=2))
    return 0 if r["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
