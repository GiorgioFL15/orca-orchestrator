"""Single-instance lock with a pid file, for the coordinator loop. Stdlib only.

A lock whose process is dead is taken over; a lock whose process is alive is refused. Two loops cannot run
at once, and a loop that died leaves nothing behind that blocks the next one.

  python3 scripts/lock.py acquire --file .orca-orchestrator/coordinator.lock   # exit 0 got it, 1 held by a live pid
  python3 scripts/lock.py release --file .orca-orchestrator/coordinator.lock
  python3 scripts/lock.py status --file .orca-orchestrator/coordinator.lock   # exit 0 only when a live pid holds it
`acquire` records the pid given by `--pid` (default: the parent process, which is the loop that called it).
"""
import argparse
import errno
import os
import sys


def alive(pid):
    try:
        os.kill(pid, 0)
    except OSError as e:
        return e.errno == errno.EPERM  # exists but belongs to someone else
    return True


def _holder(path):
    try:
        with open(path, encoding="utf-8") as f:
            return int(f.read().strip())
    except (FileNotFoundError, ValueError):
        return None


def acquire(path, pid):
    """Returns (True, None) or (False, pid of the live holder)."""
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    for _ in range(2):
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            holder = _holder(path)
            if holder is not None and holder != pid and alive(holder):
                return False, holder
            try:
                os.remove(path)  # stale: its process is gone (or the file is unreadable)
            except FileNotFoundError:
                pass
            continue
        with os.fdopen(fd, "w") as f:
            f.write(str(pid))
        return True, None
    return False, _holder(path)  # another starter won the race


def status(path):
    """("free", None) no lock file, ("stale", pid) its process is gone, ("held", pid) its process is alive."""
    holder = _holder(path)
    if holder is None:
        return "free", None
    return ("held" if alive(holder) else "stale"), holder


def release(path, pid):
    if _holder(path) == pid:
        os.remove(path)
        return True
    return False


def main(argv=None):
    ap = argparse.ArgumentParser(prog="lock")
    ap.add_argument("cmd", choices=("acquire", "release", "status"))
    ap.add_argument("--file", required=True)
    ap.add_argument("--pid", type=int, default=os.getppid())
    a = ap.parse_args(argv)
    try:
        if a.cmd == "status":
            st, holder = status(a.file)
            print(st if holder is None else f"{st}: pid {holder}")
            return 0 if st == "held" else 1
        if a.cmd == "acquire":
            ok, holder = acquire(a.file, a.pid)
            print("acquired" if ok else f"held by pid {holder}")
            return 0 if ok else 1
        print("released" if release(a.file, a.pid) else "not held by this pid")
    except OSError as ex:
        print(f"error: {ex!r}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
