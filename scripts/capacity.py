"""Can this machine take another worker? Reads free memory (and optionally swap). Stdlib only.

Usage: python3 scripts/capacity.py [--min-free-pct 15] [--max-swap-mb N]
Prints JSON {"ok": true|false|null, "free_pct", "swap_used_mb", "reason"} and exits 0.
ok is null when this platform cannot be measured: the coordinator then uses the operator's max_parallel.
"""
import argparse
import json
import re
import subprocess
import sys

UNIT_MB = {"K": 1 / 1024, "M": 1, "G": 1024, "T": 1024 * 1024}


def parse_macos_free_pct(text):
    m = re.search(r"free percentage:\s*([\d.]+)%", text or "")
    return float(m.group(1)) if m else None


def parse_macos_swap_mb(text):
    m = re.search(r"used = ([\d.]+)([KMGT])", text or "")
    return float(m.group(1)) * UNIT_MB[m.group(2)] if m else None


def parse_meminfo(text):
    """(free_pct, swap_used_mb) from /proc/meminfo; None where a field is missing."""
    kb = {k: int(v) for k, v in re.findall(r"^(\w+):\s+(\d+) kB", text or "", re.M)}
    free = 100 * kb["MemAvailable"] / kb["MemTotal"] if kb.get("MemTotal") and "MemAvailable" in kb else None
    swap = (kb["SwapTotal"] - kb["SwapFree"]) / 1024 if "SwapTotal" in kb and "SwapFree" in kb else None
    return free, swap


def decide(free_pct, swap_mb, min_free_pct, max_swap_mb):
    if free_pct is None:
        return None, "memory could not be measured on this platform"
    if free_pct < min_free_pct:
        return False, f"free memory {free_pct:.0f}% is below {min_free_pct:g}%"
    if max_swap_mb is not None and swap_mb is not None and swap_mb > max_swap_mb:
        return False, f"swap used {swap_mb:.0f} MB is above {max_swap_mb:g} MB"
    return True, "room for another worker"


def _run(argv):
    try:
        return subprocess.run(argv, capture_output=True, text=True, timeout=15).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""


def probe():
    if sys.platform == "darwin":
        return parse_macos_free_pct(_run(["memory_pressure"])), parse_macos_swap_mb(_run(["sysctl", "vm.swapusage"]))
    if sys.platform.startswith("linux"):
        try:
            with open("/proc/meminfo", encoding="utf-8") as f:
                return parse_meminfo(f.read())
        except OSError:
            pass
    return None, None  # shortcut: Windows is not measured, add a probe when someone needs it


def main(argv=None):
    ap = argparse.ArgumentParser(prog="capacity")
    ap.add_argument("--min-free-pct", type=float, default=15)
    ap.add_argument("--max-swap-mb", type=float, default=None)
    a = ap.parse_args(argv)
    free, swap = probe()
    ok, reason = decide(free, swap, a.min_free_pct, a.max_swap_mb)
    print(json.dumps({"ok": ok, "free_pct": free, "swap_used_mb": swap, "reason": reason}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
