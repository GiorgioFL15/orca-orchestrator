"""Pre-publish leak scan: secrets, Notion ids, home paths, private denylist terms. Stdlib only.

Prints file, line and rule name only; never the matched text or a denylist term.
"""
import argparse
import os
import re
import subprocess
import sys
import unicodedata

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from patterns import find_secrets, redact  # noqa: E402

ALWAYS_SKIP = {".git", "__pycache__"}
GIT_IGNORED_SKIP = (".superpowers", ".orca-orchestrator")
MAX_BYTES = 1024 * 1024
CHUNK, OVERLAP = 20000, 200
ALLOW = "leakscan:allow"
_NOTION = re.compile(r"(?i)https?://[^\s/]*notion\.(?:so|site|com)\S*?"
                     r"(?:[0-9a-f]{32}|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})")
_HOME = re.compile(r"(?:/Users|/home)/(?P<n>[A-Za-z0-9._-]+)")
_GENERIC = {"you", "me", "name", "user"}
_CTRL = re.compile(r"[\x00-\x1f\x7f]")


class ScanError(Exception):
    pass


class DenylistError(ScanError):
    pass


def _norm(s: str) -> str:
    return unicodedata.normalize("NFC", s).casefold()


def _home_hit(line: str) -> bool:
    return any(m.group("n").lower() not in _GENERIC for m in _HOME.finditer(line))


def _load_denylist(path):
    if path is None:
        return []
    try:
        with open(path, encoding="utf-8-sig") as f:
            terms = [t.strip() for t in f]
    except OSError as e:
        raise DenylistError(f"cannot read denylist: {e.strerror or e}") from None
    except UnicodeDecodeError:  # a mis-decoded term would silently match nothing
        raise DenylistError("cannot read denylist: it is not valid UTF-8") from None
    if any("\0" in t for t in terms):  # UTF-16 without a BOM decodes as UTF-8 with a NUL in every term
        raise DenylistError("cannot read denylist: it holds NUL bytes (UTF-16?); save it as UTF-8") from None
    return [_norm(t) for t in terms if t and not t.startswith("#")]


def _read(path, skipped):
    """Text of the file, or None when skipped (counted by reason)."""
    try:
        if os.path.getsize(path) > MAX_BYTES:
            skipped["too_large"] += 1
            return None
        with open(path, "rb") as f:
            data = f.read()
    except OSError:
        raise ScanError("cannot read a file under root") from None
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return data.decode("utf-16", errors="replace")
    if b"\0" in data[:8192]:
        skipped["binary"] += 1
        return None
    return data.decode("utf-8", errors="replace")


def _git_ignored(root, rel):
    try:
        return subprocess.run(["git", "-C", root, "check-ignore", "-q", rel],
                              capture_output=True).returncode == 0
    except OSError:
        return False


def _chunks(line):
    if len(line) <= CHUNK:
        return [line]
    return [line[i:i + CHUNK] for i in range(0, len(line), CHUNK - OVERLAP)]


def _comp_hit(rel, terms):
    return any(t in _norm(c) for c in rel.split(os.sep) for t in terms)


def _whole_hit(rel, terms):
    n = _norm(rel.replace(os.sep, "/"))
    return any(t in n for t in terms)


def _name_hit(rel, terms):
    return _comp_hit(rel, terms) or _whole_hit(rel, terms)


def display(rel, terms):
    """Printable path: hidden whole when it holds a term, secrets redacted, control chars escaped."""
    if _whole_hit(rel, terms):  # hiding only the matched component can leave part of a spanning term visible
        return "<redacted>"
    p = _CTRL.sub(lambda m: "\\x%02x" % ord(m.group()), redact(rel))
    return p.encode("ascii", "backslashreplace").decode("ascii")


def _scan(root, terms):
    if not os.path.isdir(root):
        raise ScanError("root is not a directory")
    out = set()
    skipped = {"binary": 0, "too_large": 0}
    def fail(_e):
        raise ScanError("cannot read a directory under root")

    for dirpath, dirs, files in os.walk(root, followlinks=False, onerror=fail):
        keep = []
        for d in dirs:
            rel_d = os.path.relpath(os.path.join(dirpath, d), root)
            if d in ALWAYS_SKIP or (d in GIT_IGNORED_SKIP and _git_ignored(root, rel_d)):
                continue
            if _name_hit(rel_d, terms):
                out.add((rel_d, 0, "denylist"))
            keep.append(d)
        dirs[:] = keep
        for name in files:
            full = os.path.join(dirpath, name)
            if name in ALWAYS_SKIP or os.path.islink(full):  # a linked worktree's .git is a file
                continue
            rel = os.path.relpath(full, root)
            if _name_hit(rel, terms):
                out.add((rel, 0, "denylist"))
            text = _read(full, skipped)
            if text is None:
                continue
            for n, line in enumerate(text.splitlines(), 1):
                if any(t in _norm(line) for t in terms):
                    out.add((rel, n, "denylist"))
                allowed = ALLOW in line
                for c in _chunks(line):
                    if find_secrets(c):
                        out.add((rel, n, "secret"))
                    if allowed:
                        continue
                    if _NOTION.search(c):
                        out.add((rel, n, "notion_url"))
                    if _home_hit(c):
                        out.add((rel, n, "home_path"))
    return [{"file": f, "line": n, "rule": r} for f, n, r in sorted(out)], skipped


def scan(root: str, denylist_path: str | None) -> list[dict]:
    return _scan(root, _load_denylist(denylist_path))[0]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--root", default=".")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--denylist", help="file of private terms, one per line (kept outside the repo)")
    g.add_argument("--no-denylist", action="store_true", help="explicitly scan without a denylist")
    a = ap.parse_args(argv)
    try:
        terms = _load_denylist(a.denylist)
        findings, skipped = _scan(a.root, terms)
    except ScanError as e:
        print(e, file=sys.stderr)
        return 2
    for f in findings:
        print(f"{display(f['file'], terms)}:{f['line']} {f['rule']}")
    if any(skipped.values()):
        print("skipped: " + " ".join(f"{k}={v}" for k, v in skipped.items()), file=sys.stderr)
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
