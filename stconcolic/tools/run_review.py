"""Experiments requested by the review, in one resumable command (WSL, venv active):

  1. longer budget: own + tc with ours (accel), statepool and afl_seg, 5 seeds,
     300 s CPU per run, written to results/raw_long (the regular results stay untouched);
  2. AFL with long executions on the uptime set: afl_long (1e8 cycles per execution) and
     afl_huge (1e9 cycles), 5 seeds, 30 s, written to results/raw;
  3. summary: results/summary/review.txt (+ tables.txt regenerated).

usage:  python tools/run_review.py --jobs 6                # about 2.5 h on 6 cores
        python tools/run_review.py --jobs 6 --seconds 180  # shorter (about 1.5 h)
        python tools/run_review.py --only uptime summary   # selected steps: long uptime summary
Already finished runs are skipped, so the command can be interrupted and restarted.
"""
import argparse
import os
import platform
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = sys.executable


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--jobs", type=int, default=max(1, (os.cpu_count() or 2) // 2))
    ap.add_argument("--seconds", type=int, default=300)
    ap.add_argument("--seeds", nargs="*", default=["0", "1", "2", "3", "4"])
    ap.add_argument("--only", nargs="*")
    a = ap.parse_args()
    if platform.system() == "Windows":
        sys.exit("AFL needs Linux: run inside WSL")
    os.environ.setdefault("AFL_DIR", os.path.join(HERE, "external", "afl"))
    j = ["--jobs", str(a.jobs)]
    sec = str(a.seconds)
    steps = []
    for st in ("own", "tc"):
        steps.append(("long", {"STC_RAW": os.path.join("results", "raw_long")},
                      [PY, "run_eval.py", "--set", st, "--seconds", sec, "--seeds", *a.seeds,
                       "--engines", "accel", "statepool", *j]))
        steps.append(("long", {"STC_RAW": os.path.join("results", "raw_long")},
                      [PY, "tools/afl_eval.py", "--set", st, "--seconds", sec, "--seeds", *a.seeds,
                       "--variants", "afl_seg", *j]))
    steps.append(("uptime", {}, [PY, "tools/afl_eval.py", "--set", "uptime", "--seconds", "30",
                                 "--seeds", "0", "1", "2", "3", "4",
                                 "--variants", "afl_long", "afl_huge", *j]))
    steps.append(("summary", {}, [PY, "analysis.py", "--out", "results/summary"]))
    steps.append(("summary", {}, [PY, "tools/review_summary.py"]))
    log = open(os.path.join(HERE, "results", "review_run.log"), "a")
    log.write(f"\n##### {time.strftime('%Y-%m-%d %H:%M')} {' '.join(sys.argv)}\n")
    t0 = time.time()
    for kind, env, cmd in steps:
        if a.only and kind not in a.only:
            continue
        msg = f"\n=== [{(time.time() - t0) / 60:5.1f} min] {' '.join(cmd[1:])}"
        print(msg, flush=True)
        log.write(msg + "\n")
        p = subprocess.Popen(cmd, cwd=HERE, env=dict(os.environ, **env), stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, text=True)
        for line in p.stdout:
            print(line, end="", flush=True)
            log.write(line)
            log.flush()
        if p.wait():
            print(f"!!! exit code {p.returncode} (continuing)", flush=True)
    msg = f"\nfinished after {(time.time() - t0) / 60:.0f} min"
    print(msg)
    log.write(msg + "\n")


if __name__ == "__main__":
    main()
