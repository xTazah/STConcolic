"""Mutation analysis of the test suites produced by each engine (results/raw/*.json).

A mutant is killed by a suite if some test produces a different VAR_OUTPUT vector at some
cycle that is executed in both runs (fast-forward skips stutter cycles; this can only
*under*-count kills, never invent them). Writes results/mutation/<set>__<bench>.json.

usage: python mutation_eval.py --set own [--bench ...] [--mutants 40] [--jobs 2]
       python mutation_eval.py --summary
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
from stconcolic.engines import SegmentConcolic  # noqa: E402
ENGINES = ["accel", "unroll", "statepool", "freeq", "afl_seg", "afl_cyc"]
from stconcolic.mutate import mutants  # noqa: E402
from run_eval import bench_path, bench_files, RAW  # noqa: E402

OUT = os.path.join(HERE, "results", "mutation")
MAX_CYCLES = 30_000   # executed (not skipped) cycles per test run


def _key(test):
    return json.dumps(test, sort_keys=True)


def evaluate(args):
    setname, bench, n_mut = args
    prog = parse_file(bench_path(setname, bench))
    suites = {}
    for e in ENGINES:
        f = os.path.join(RAW, f"{setname}__{bench}__{e}__s0.json")
        if os.path.exists(f):
            suites[e] = [[(dict(i), int(r)) for i, r in t] for t in json.load(open(f)).get("suite", [])]
    tests = {}
    for e, s in suites.items():
        for t in s:
            tests.setdefault(_key(t), t)
    t0 = time.time()
    orig_runner = SegmentConcolic(prog, seconds=0)
    orig = {k: orig_runner.trace_outputs(t, MAX_CYCLES) for k, t in tests.items()}
    killed_by_test = {}
    muts = mutants(prog, limit=n_mut)
    for mi, (op, mprog) in enumerate(muts):
        try:
            runner = SegmentConcolic(mprog, seconds=0)
        except Exception:
            continue
        kills = set()
        for k, t in tests.items():
            try:
                out = runner.trace_outputs(t, MAX_CYCLES)
            except Exception:
                kills.add(k)       # crash = observable difference
                continue
            o = orig[k]
            if any(o[i] != out[i] for i in o.keys() & out.keys()):
                kills.add(k)
        killed_by_test[mi] = kills
    res = {"set": setname, "bench": bench, "n_mutants": len(muts),
           "ops": [op for op, _ in muts], "engines": {}, "seconds": time.time() - t0}
    any_killed = {mi for mi, ks in killed_by_test.items() if ks}
    for e, s in suites.items():
        keys = {_key(t) for t in s}
        killed = sorted(mi for mi, ks in killed_by_test.items() if ks & keys)
        res["engines"][e] = {"killed": killed, "suite_size": len(s),
                             "suite_cycles": sum(r for t in s for _, r in t)}
    res["killed_by_any"] = sorted(any_killed)
    os.makedirs(OUT, exist_ok=True)
    json.dump(res, open(os.path.join(OUT, f"{setname}__{bench}.json"), "w"))
    line = " ".join(f"{e}={len(v['killed'])}" for e, v in res["engines"].items())
    return f"{setname}:{bench:14s} mutants={len(muts):3d} any={len(any_killed):3d} {line} ({res['seconds']:.0f}s)"


def summary():
    tot = {}
    rows = []
    for f in sorted(glob.glob(os.path.join(OUT, "*.json"))):
        r = json.load(open(f))
        rows.append(r)
        for e, v in r["engines"].items():
            a = tot.setdefault((r["set"], e), [0, 0, 0])
            a[0] += len(v["killed"])
            a[1] += r["n_mutants"]
            a[2] += len(r["killed_by_any"])
    print(f"{'set':5s} {'engine':10s} {'killed':>7s} {'mutants':>8s} {'score':>6s} {'rel.':>6s}")
    for (s, e), (k, n, anyk) in sorted(tot.items()):
        print(f"{s:5s} {e:10s} {k:7d} {n:8d} {k / max(n, 1):6.1%} {k / max(anyk, 1):6.1%}")


def main():
    global MAX_CYCLES
    ap = argparse.ArgumentParser()
    ap.add_argument("--set", default="own")
    ap.add_argument("--bench", nargs="*")
    ap.add_argument("--mutants", type=int, default=40)
    ap.add_argument("--max-cycles", type=int, default=MAX_CYCLES, help="executed cycles per test run")
    ap.add_argument("--jobs", type=int, default=2)
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--summary", action="store_true")
    a = ap.parse_args()
    if a.summary:
        summary()
        return
    benches = [os.path.basename(f)[:-3] for f in bench_files(a.set)]
    if a.bench:
        benches = [b for b in benches if b in a.bench]
    MAX_CYCLES = a.max_cycles
    todo = [(a.set, b, a.mutants) for b in benches
            if a.force or not os.path.exists(os.path.join(OUT, f"{a.set}__{b}.json"))]
    with Pool(a.jobs) as p:
        for line in p.imap_unordered(evaluate, todo):
            print(line, flush=True)


if __name__ == "__main__":
    main()
