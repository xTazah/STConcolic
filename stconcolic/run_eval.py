"""Run engines on benchmarks. One JSON per (benchmark, engine) in results/raw/, resumable.

usage: python run_eval.py [--seconds 40] [--bench a b] [--engines accel unroll] [--jobs 2] [--force]
       python run_eval.py --summary
"""
import argparse
import glob
import json
import os
import sys
import time
from multiprocessing import Pool

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from stconcolic.parser import parse_file  # noqa: E402
from stconcolic.engines import ENGINES  # noqa: E402

RAW = os.path.join(HERE, "results", "raw")


def run_pair(args):
    bench, engine, seconds, tag = args
    prog = parse_file(os.path.join(HERE, "bench", bench + ".st"))
    t = time.time()
    r = ENGINES[engine](prog, seconds=seconds).run()
    r["wall"] = time.time() - t
    r["seconds"] = seconds
    r["bench"] = bench
    with open(os.path.join(RAW, f"{bench}__{engine}{tag}.json"), "w") as f:
        json.dump(r, f, default=str)
    return f"{bench:14s} {engine:10s} cov={r['covered']:3d}/{r['total']:3d} tests={r['tests']:5d} " \
           f"solver={r['solver_calls']:5d} maxcyc={r['max_test_cycles']:6d} wall={r['wall']:.0f}s"


def summary(tag=""):
    rows = {}
    for f in sorted(glob.glob(os.path.join(RAW, f"*{tag}.json"))):
        r = json.load(open(f))
        rows.setdefault(r["bench"], {})[r["engine"]] = r
    engines = list(ENGINES)
    print(f"{'benchmark':14s} " + " ".join(f"{e:>16s}" for e in engines))
    for b, d in rows.items():
        cells = []
        for e in engines:
            if e not in d:
                cells.append(f"{'-':>16s}")
                continue
            r = d[e]
            t_last = r["log"][-2][0] if len(r["log"]) > 1 else 0.0
            extra = f"[{r['claimed']}]" if e == "freeq" else ""
            cells.append(f"{r['covered']:>3d}/{r['total']:<3d}{extra} @{t_last:5.1f}s".rjust(16))
        print(f"{b:14s} " + " ".join(cells))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=float, default=40)
    ap.add_argument("--bench", nargs="*")
    ap.add_argument("--engines", nargs="*", default=list(ENGINES))
    ap.add_argument("--jobs", type=int, default=2)
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--tag", default="")
    ap.add_argument("--summary", action="store_true")
    args = ap.parse_args()
    os.makedirs(RAW, exist_ok=True)
    if args.summary:
        summary(args.tag)
        return
    benches = sorted(os.path.basename(f)[:-3] for f in glob.glob(os.path.join(HERE, "bench", "*.st")))
    if args.bench:
        benches = [b for b in benches if b in args.bench]
    todo = [(b, e, args.seconds, args.tag) for b in benches for e in args.engines
            if args.force or not os.path.exists(os.path.join(RAW, f"{b}__{e}{args.tag}.json"))]
    with Pool(args.jobs) as pool:
        for line in pool.imap_unordered(run_pair, todo):
            print(line, flush=True)


if __name__ == "__main__":
    main()
