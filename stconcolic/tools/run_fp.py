"""Everything for the REAL accumulator study in one resumable command (about 30-40 minutes
on 6 cores; `--long` adds two plain 4e7-cycle runs, about 30-60 more minutes).

usage (WSL, venv active, in stconcolic/):
  python tools/run_fp.py --afl --jobs 6            # full run
  python tools/run_fp.py --only tests hunt confirm # selected steps
  python tools/run_fp.py --afl --long --jobs 6     # plus the FT_INT / FT_INT2 long runs
Steps: tests fetch hunt confirm ffcheck eval afl tables tc long
Output: results/bughunt_fp/ (report.txt, c_confirm.txt), results/ffcheck_fp/, results/raw/fp__*,
        results/summary/tables.txt, results/naive_long/, validation/stall_check/, results/fp_run.log
"""
import argparse
import os
import platform
import shutil
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = sys.executable
SEEDS = ["0", "1", "2", "3", "4"]
HUNT_SETS = ["fp", "num", "lib", "app", "tc", "own", "uptime"]
ENGINES = ["accel_fp", "accel", "accel_nolasso", "unroll", "statepool", "freeq"]


def steps(a):
    j = ["--jobs", str(a.jobs)]
    s = [("tests", [PY, "tests/test_semantics.py"], None),
         ("tests", [PY, "tests/test_float_accel.py"], None),
         ("fetch", [PY, "tools/fetch_oscat_num.py"], None)]
    for st in HUNT_SETS:
        s.append(("hunt", [PY, "tools/bug_hunt.py", "--set", st, "--fp", "--seconds", "20",
                           "--force", *j], None))
    s.append(("hunt", [PY, "tools/bug_hunt.py", "--fp", "--report"], "results/bughunt_fp/report.txt"))
    s.append(("confirm", [PY, "tools/c_confirm.py", "--dir", "results/bughunt_fp"], None))
    s.append(("ffcheck", "parallel", None))
    s.append(("eval", [PY, "run_eval.py", "--set", "fp", "--seconds", "30", "--seeds", *SEEDS,
                       "--engines", *ENGINES, "--force", *j], None))
    s.append(("afl", [PY, "tools/afl_eval.py", "--set", "fp", "--seconds", "30", "--seeds", *SEEDS,
                      "--variants", "afl_seg", "afl_cyc", "afl_long", *j], None))
    s.append(("tables", [PY, "analysis.py", "--out", "results/summary"], None))
    s.append(("tc", [PY, "tools/tc_stall_export.py"], None))
    s.append(("long", "long", None))
    return s


def run(cmd, log, out=None):
    print(f"\n=== {' '.join(cmd[1:])}", flush=True)
    log.write(f"\n=== {' '.join(cmd[1:])}\n")
    p = subprocess.Popen(cmd, cwd=HERE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    text = []
    for line in p.stdout:
        print(line, end="", flush=True)
        log.write(line)
        log.flush()
        text.append(line)
    p.wait()
    if out:
        open(os.path.join(HERE, out), "w").write("".join(text))
    if p.returncode:
        print(f"!!! exit code {p.returncode} (continuing)", flush=True)
        log.write(f"!!! exit code {p.returncode}\n")


def parallel(cmds, log, jobs):
    """Run independent single-process commands side by side; outputs go to files."""
    todo, running = list(cmds), []
    while todo or running:
        while todo and len(running) < jobs:
            cmd, out = todo.pop(0)
            f = open(os.path.join(HERE, out), "w")
            running.append((subprocess.Popen(cmd, cwd=HERE, stdout=f, stderr=subprocess.STDOUT), out, f))
        time.sleep(2)
        for r in list(running):
            if r[0].poll() is not None:
                r[2].close()
                tail = open(os.path.join(HERE, r[1])).read().strip().splitlines()[-1:]
                msg = f"   {r[1]}: {tail[0] if tail else '(no output)'}"
                print(msg, flush=True)
                log.write(msg + "\n")
                running.remove(r)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--jobs", type=int, default=max(1, (os.cpu_count() or 2) // 2))
    ap.add_argument("--afl", action="store_true", help="AFL baseline on set fp (Linux/WSL)")
    ap.add_argument("--long", action="store_true", help="plain 4e7-cycle runs of FT_INT / FT_INT2")
    ap.add_argument("--only", nargs="*")
    a = ap.parse_args()
    if a.afl:
        if platform.system() == "Windows":
            sys.exit("AFL needs Linux: run inside WSL")
        os.environ.setdefault("AFL_DIR", os.path.join(HERE, "external", "afl"))
    os.makedirs(os.path.join(HERE, "results", "bughunt_fp"), exist_ok=True)
    os.makedirs(os.path.join(HERE, "results", "ffcheck_fp"), exist_ok=True)
    log = open(os.path.join(HERE, "results", "fp_run.log"), "a")
    log.write(f"\n##### {time.strftime('%Y-%m-%d %H:%M')} {' '.join(sys.argv)}\n")
    t0 = time.time()
    for kind, cmd, out in steps(a):
        if a.only and kind not in a.only:
            continue
        if kind == "afl" and not a.afl or kind == "long" and not a.long:
            continue
        if kind == "confirm" and not shutil.which("gcc"):
            print("\n=== c_confirm skipped: gcc not found (run in WSL)")
            continue
        print(f"\n[{time.time() - t0:6.0f} s] step {kind}", flush=True)
        if cmd == "parallel":
            parallel([([PY, "tools/ff_check.py", "--set", st, "--tests", "10", "--max-rep",
                        "20000", "--float-accel", "--seed", "31"],
                       f"results/ffcheck_fp/full_{st}.txt") for st in HUNT_SETS], log, a.jobs)
        elif cmd == "long":
            parallel([([PY, "tools/naive_long.py", "--set", "num", "--bench", b, "--inputs",
                        "IN=-99", "--cycles", "40000000"], f"results/naive_long/{b}.out")
                      for b in ("FT_INT", "FT_INT2")], log, 2)
        else:
            run(cmd, log, out)
    msg = f"\nfinished after {(time.time() - t0) / 60:.0f} min"
    print(msg)
    log.write(msg + "\n")


if __name__ == "__main__":
    main()
