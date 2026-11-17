"""Fingerprint a worktree so a read-only review can prove it changed nothing. Stdlib only.

sha256 over HEAD, the binary diff of tracked files against HEAD, and every untracked (not ignored)
file path with a digest of its bytes. Usage: python3 scripts/fingerprint.py --worktree W
"""
import argparse
import hashlib
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from verify import GIT_ENV, GIT_SAFE  # noqa: E402  same git hardening as verify: the reviewer can set config too


def _git(wt, *args):
    p = subprocess.run(["git", *GIT_SAFE, *args], cwd=wt, capture_output=True, env={**os.environ, **GIT_ENV})
    if p.returncode:
        raise RuntimeError(f"git {args[0]} failed")
    return p.stdout


def _file_digest(path):
    if os.path.islink(path):  # hash where the link points, never follow it
        return hashlib.sha256(b"link:" + os.fsencode(os.readlink(path))).digest()
    if os.path.isdir(path):  # a nested repository shows up as a directory entry
        return hashlib.sha256(b"dir").digest()
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.digest()


def fingerprint(worktree: str) -> str:
    h = hashlib.sha256()
    h.update(_git(worktree, "rev-parse", "HEAD"))
    diff = _git(worktree, "diff", "--binary", "--no-color", "--no-ext-diff", "--no-textconv", "HEAD", "--")
    h.update(len(diff).to_bytes(8, "big") + diff)
    untracked = _git(worktree, "ls-files", "--others", "--exclude-standard", "-z").split(b"\0")
    for rel in sorted(p for p in untracked if p):
        h.update(rel + b"\0" + _file_digest(os.path.join(os.fsencode(worktree), rel)))
    return h.hexdigest()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="fingerprint", description=__doc__.splitlines()[0])
    ap.add_argument("--worktree", required=True)
    a = ap.parse_args(argv)
    try:
        print(fingerprint(a.worktree))
    except (OSError, RuntimeError):
        print("error: not a readable git worktree", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
