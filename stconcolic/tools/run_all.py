"""Run the complete evaluation on your own machine (Windows, Linux, macOS or WSL).

Everything is resumable: finished runs are skipped, so you can stop with Ctrl+C at any time
and start again later. Budgets are CPU time per run, so running many jobs in parallel does
not distort the comparison (keep jobs <= number of physical cores).

usage:
  python tools/run_all.py                 # concolic engines + mutation + tables/plots
  python tools/run_all.py --jobs 6
  python tools/run_all.py --afl           # also the AFL baseline (Linux/WSL only)
  python tools/run_all.py --only tables   # just regenerate tables/plots from results/raw
"""
import argparse
import os
import platform
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SEEDS = ["0", "1", "2", "3", "4"]
PY = sys.executable


def steps(jobs, afl):
    j = ["--jobs", str(jobs)]
    s = [
        ("concolic", [PY, "run_eval.py", "--set", "own", "--seconds", "30", "--seeds", *SEEDS, *j]),
        ("concolic", [PY, "run_eval.py", "--set", "tc", "--seconds", "30", "--seeds", *SEEDS, *j]),
        ("concolic", [PY, "run_eval.py", "--set", "uptime", "--seconds", "30", "--seeds", *SEEDS, *j]),
        ("concolic", [PY, "run_eval.py", "--set", "app", "--seconds", "8", "--seeds", *SEEDS, *j]),
    ]
    if afl:
        for st, sec in (("own", "30"), ("tc", "30"), ("uptime", "30"), ("app", "8")):
            s.append(("afl", [PY, "tools/afl_eval.py", "--set", st, "--seconds", sec,
                              "--seeds", *SEEDS, *j]))
    for st in ("own", "app", "tc"):
        s.append(("mutation", [PY, "mutation_eval.py", "--set", st, *j]))
    s += [
        ("bughunt", [PY, "tools/bug_hunt.py", "--set", "tc", "--seconds", "20", *j]),
        ("bughunt", [PY, "tools/bug_hunt.py", "--set", "app", "--seconds", "20", *j]),
        ("bughunt", [PY, "tools/bug_hunt.py", "--set", "lib", "--seconds", "10", *j]),
        ("tables", [PY, "analysis.py", "--out", "results/summary"]),
        ("tables", [PY, "plots.py"]),
        ("tables", [PY, "tools/bug_hunt.py", "--report"]),
    ]
    return s


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--jobs", type=int, default=max(1, (os.cpu_count() or 2) // 2))
    ap.add_argument("--afl", action="store_true", help="also run AFL (needs Linux/WSL)")
    ap.add_argument("--only", nargs="*", help="concolic afl mutation bughunt tables")
    a = ap.parse_args()
    if a.afl and platform.system() == "Windows":
        sys.exit("AFL needs Linux: run this inside WSL (see tools/RUN_LOCAL.md)")
    if a.afl:
        os.environ.setdefault("AFL_DIR", os.path.join(HERE, "external", "afl"))
    t0 = time.time()
    for kind, cmd in steps(a.jobs, a.afl):
        if a.only and kind not in a.only:
            continue
        print(f"\n=== [{time.time() - t0:7.0f}s] {' '.join(cmd[1:])}", flush=True)
        r = subprocess.run(cmd, cwd=HERE)
        if r.returncode:
            print(f"!!! step failed with exit code {r.returncode} (continuing)", flush=True)
    print(f"\nall steps finished after {(time.time() - t0) / 3600:.1f} h")


if __name__ == "__main__":
    main()
