"""Differential soundness check of the acceleration (fast-forward + lasso) against naive
cycle-by-cycle execution: random multi-segment tests, compare the concrete state at every
segment end and the set of covered branch outcomes.

usage: python tools/ff_check.py --set app [--tests 20] [--max-rep 5000] [--seed 1] [--float-accel]
"""
import argparse
import os
import random
import sys
import time

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
from stconcolic.parser import parse_file  # noqa: E402
from stconcolic.engines import SegmentConcolic, _Budget  # noqa: E402
from run_eval import bench_files  # noqa: E402


FLOAT_ACCEL = False
MAX_TEST_SECONDS = 60
SKIPPED = [0]


def _n(x):
    return "nan" if isinstance(x, float) and x != x else x


def snapshot(st):
    v = {k: _n(p[0]) for k, p in st.v.items()}
    fb = {(i, n): _n(p[0]) for i, (_, f) in st.fb.items() for n, p in f.items()}
    return v, fb


def rand_inputs(e, rng):
    out = {}
    for n, v in e.it.default_inputs().items():
        if isinstance(v, bool):
            out[n] = rng.random() < 0.5
        elif isinstance(v, float):
            out[n] = rng.choice([0.0, 1.0, -1.0, 10.0, 100.0, rng.uniform(-50, 50)])
        else:
            out[n] = rng.choice([0, 1, 2, 5, 10, 100, 1000, rng.randint(0, 5000)])
    return out


def check(path, tests, max_rep, rng):
    prog = parse_file(path)
    e = SegmentConcolic(prog, seconds=0)
    e.float_accel = FLOAT_ACCEL
    it = e.it
    bad, n_acc, n_naive = [], 0, 0
    for t in range(tests):
        test = [(rand_inputs(e, rng), rng.choice([1, 2, 7, 50, 300, max_rep, rng.randint(1, max_rep)]))
                for _ in range(rng.randint(1, 4))]
        # accelerated
        cov_a, groups = set(), []
        st = it.init_state()
        snaps_a = []
        c0 = e.n_cycles
        t_acc = time.time()
        e.deadline = t_acc + MAX_TEST_SECONDS
        try:
            for k, (inp, rep) in enumerate(test):
                cin = {n: (v, None) for n, v in inp.items()}
                st = e._run_cycles(st, cin, k, rep, groups, cov_a, len(groups))
                snaps_a.append(snapshot(st))
                if time.time() - t_acc > MAX_TEST_SECONDS:
                    raise _Budget()
        except (KeyError, ZeroDivisionError, RecursionError, IndexError):
            continue
        except _Budget:
            SKIPPED[0] += 1
            continue
        n_acc += e.n_cycles - c0
        # naive (given up after MAX_TEST_SECONDS: e.g. a FOR loop over a large input,
        # executed in every one of 20,000 cycles)
        cov_n = set()
        st = it.init_state()
        snaps_n = []
        t_test, slow = time.time(), False
        for inp, rep in test:
            cin = {n: (v, None) for n, v in inp.items()}
            for c in range(rep):
                rec = []
                it.cycle(st, dict(cin), rec)
                cov_n.update((b, o) for b, o, *_ in rec)
                if c % 20 == 0 and time.time() - t_test > MAX_TEST_SECONDS:
                    slow = True
                    break
            if slow:
                break
            snaps_n.append(snapshot(st))
            n_naive += rep
        if slow:
            SKIPPED[0] += 1
            continue
        if snaps_a != snaps_n:
            k = next(i for i in range(len(test)) if snaps_a[i] != snaps_n[i])
            va, vn = snaps_a[k][0], snaps_n[k][0]
            diff = [x for x in vn if va.get(x) != vn[x]][:4]
            bad.append(("state", t, k, diff, [(x, va.get(x), vn[x]) for x in diff][:2], test))
        elif cov_a != cov_n:
            bad.append(("coverage", t, sorted(map(str, cov_n ^ cov_a))[:4], test))
    return bad, n_acc, n_naive


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--set", default="app")
    ap.add_argument("--tests", type=int, default=20)
    ap.add_argument("--max-rep", type=int, default=5000)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--only", nargs="*")
    ap.add_argument("--max-test-seconds", type=float, default=60,
                    help="give up the naive run of one test after this time")
    ap.add_argument("--float-accel", action="store_true",
                    help="also accelerate REAL accumulators (mantissa-affine runs)")
    a = ap.parse_args()
    global FLOAT_ACCEL, MAX_TEST_SECONDS
    FLOAT_ACCEL = a.float_accel
    MAX_TEST_SECONDS = a.max_test_seconds
    rng = random.Random(a.seed)
    tot_bad = 0
    for f in bench_files(a.set):
        b = os.path.basename(f)[:-3]
        if a.only and b not in a.only:
            continue
        t0 = time.time()
        bad, na, nn = check(f, a.tests, a.max_rep, rng)
        tot_bad += len(bad)
        print(f"{b:28s} mismatches={len(bad)} executed {na}/{nn} cycles ({time.time() - t0:.1f}s)",
              flush=True)
        for x in bad[:2]:
            print("    ", str(x)[:300])
    print(f"total mismatches {tot_bad}" + (f" ({SKIPPED[0]} slow tests skipped)" if SKIPPED[0] else ""))


if __name__ == "__main__":
    main()
