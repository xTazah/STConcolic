"""Run engines on benchmarks. One JSON per (benchmark, engine) in results/raw/, resumable.

Benchmark sets:
  own   bench/*.st                     hand-written timer-heavy programs
  app   external/oscat_app/*.st        OSCAT FBs wrapped with fixed realistic TIME parameters
  lib   external/oscat/*.st            OSCAT FBs with TIME parameters as free inputs
(run tools/fetch_oscat.py first for app/lib)

usage: python run_eval.py --set own [--seconds 40] [--bench a b] [--engines accel unroll]
                          [--jobs 2] [--force] [--limit N] [--offset K]
       python run_eval.py --summary [--set own]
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

RAW = os.path.join(HERE, os.environ.get("STC_RAW", os.path.join("results", "raw")))   # STC_RAW: other result dir
SETS = {"own": os.path.join(HERE, "bench"),
        "app": os.path.join(HERE, "external", "oscat_app"),
        "lib": os.path.join(HERE, "external", "oscat"),
        "tc": os.path.join(HERE, "external", "twincat"),
        "uptime": os.path.join(HERE, "bench_uptime"),
        "fp": os.path.join(HERE, "bench_fp"),
        "num": os.path.join(HERE, "external", "oscat_num")}


def bench_files(setname):
    return sorted(glob.glob(os.path.join(SETS[setname], "*.st")))


def bench_path(setname, name):
    return os.path.join(SETS[setname], name + ".st")


def raw_name(setname, bench, engine, seed):
    return os.path.join(RAW, f"{setname}__{bench}__{engine}__s{seed}.json")


def run_pair(args):
    setname, bench, engine, seconds, seed = args
    prog = parse_file(bench_path(setname, bench))
    t = time.time()
    try:
        e = ENGINES[engine](prog, seconds=seconds, seed=seed)
        e.it.hunt_overflows = setname in ("uptime", "fp")   # event targets only in these studies
        if setname == "fp":
            # REAL accumulator study: every engine records stalls it runs into; the segment
            # engines may hold an activated accumulator for 2^27 cycles (only accel_fp can
            # afford to execute that hold)
            e.it.fp_events = True
            if hasattr(e, "stall_holds"):
                e.stall_holds = (2 ** 27,)
                e.keep_unrelated = True
                e.max_exec_per_test = 60_000
        if hasattr(e, "validate_seconds"):
            e.validate_seconds = 20 if seed == 0 else 0   # ground-truth replay on seed 0
        r = e.run()
    except Exception as ex:   # unsupported construct reached during search
        r = {"engine": engine, "error": f"{type(ex).__name__}: {ex}", "covered": 0,
             "total": prog.n_branch_outcomes, "tests": 0, "max_test_cycles": 0, "log": [],
             "claimed": 0}
    r["wall"] = time.time() - t
    r["seconds"] = seconds
    r["bench"] = bench
    r["set"] = setname
    r["seed"] = seed
    with open(raw_name(setname, bench, engine, seed), "w") as f:
        json.dump(r, f, default=str)
    extra = f" claimed={r['claimed']}" if engine == "freeq" else ""
    return f"{setname}:{bench:14s} s{seed} {engine:10s} cov={r['covered']:3d}/{r['total']:3d} tests={r['tests']:5d} " \
           f"maxcyc={r['max_test_cycles']:8d} wall={r['wall']:.0f}s{extra}"


def load(setname=None, seed=0):
    """rows[(set, bench)][engine] = result of one seed (default 0)."""
    rows = {}
    for (s, b), d in load_all(setname).items():
        for e, runs in d.items():
            for r in runs:
                if r.get("seed", 0) == seed:
                    rows.setdefault((s, b), {})[e] = r
    return rows


def load_all(setname=None):
    """rows[(set, bench)][engine] = [results over seeds]."""
    rows = {}
    for f in sorted(glob.glob(os.path.join(RAW, f"{setname + '__' if setname else ''}*.json"))):
        r = json.load(open(f))
        if setname and r.get("set") != setname:
            continue
        if "error" in r:
            continue
        rows.setdefault((r.get("set"), r["bench"]), {}).setdefault(r["engine"], []).append(r)
    return rows


def summary(setname=None):
    rows = load(setname)
    engines = list(ENGINES)
    print(f"{'benchmark':22s} " + " ".join(f"{e:>17s}" for e in engines))
    for (s, b), d in rows.items():
        cells = []
        for e in engines:
            if e not in d:
                cells.append(f"{'-':>17s}")
                continue
            r = d[e]
            t_last = r["log"][-2][0] if len(r["log"]) > 1 else 0.0
            extra = f"[{r['claimed']}]" if e == "freeq" else ""
            cells.append(f"{r['covered']:>3d}/{r['total']:<3d}{extra} @{t_last:5.1f}s".rjust(17))
        print(f"{s + ':' + b:22s} " + " ".join(cells))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--set", default="own", choices=list(SETS))
    ap.add_argument("--seconds", type=float, default=40)
    ap.add_argument("--bench", nargs="*")
    ap.add_argument("--engines", nargs="*", default=list(ENGINES))
    ap.add_argument("--jobs", type=int, default=2)
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--summary", action="store_true")
    ap.add_argument("--limit", type=int, default=0, help="max number of pairs to run now")
    ap.add_argument("--seeds", type=int, nargs="*", default=[0])
    args = ap.parse_args()
    os.makedirs(RAW, exist_ok=True)
    if args.summary:
        summary(args.set)
        return
    benches = [os.path.basename(f)[:-3] for f in bench_files(args.set)]
    if args.bench:
        benches = [b for b in benches if b in args.bench]
    todo = [(args.set, b, e, args.seconds, s) for s in args.seeds for b in benches
            for e in args.engines
            if args.force or not os.path.exists(raw_name(args.set, b, e, s))]
    if args.limit:
        todo = todo[:args.limit]
    print(f"{len(todo)} runs", flush=True)
    with Pool(args.jobs) as pool:
        for line in pool.imap_unordered(run_pair, todo):
            print(line, flush=True)


if __name__ == "__main__":
    main()
