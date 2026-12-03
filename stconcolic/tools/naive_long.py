"""Plain cycle-by-cycle execution of one program for a very long hold (no acceleration),
printing the outputs at checkpoints. Used to show that OSCAT's double-REAL integrator
FT_INT2 keeps integrating where FT_INT stalls. Resumable (state is pickled).

usage: python tools/naive_long.py --set num --bench FT_INT2 --inputs IN=-99 --cycles 40000000
"""
import argparse
import os
import pickle
import sys
import time

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
from stconcolic.parser import parse_file  # noqa: E402
from stconcolic.interp import Interp  # noqa: E402
from run_eval import bench_path  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--set", required=True)
    ap.add_argument("--bench", required=True)
    ap.add_argument("--inputs", nargs="*", default=[], help="NAME=value ...")
    ap.add_argument("--cycles", type=float, default=4e7)
    ap.add_argument("--every", type=float, default=2e6, help="checkpoint distance")
    a = ap.parse_args()
    it = Interp(parse_file(bench_path(a.set, a.bench)))
    inp = dict(it.default_inputs())
    for kv in a.inputs:
        k, v = kv.split("=")
        old = inp[k.upper()]
        inp[k.upper()] = (v.upper() == "TRUE") if isinstance(old, bool) else type(old)(float(v))
    out = os.path.join(HERE, "results", "naive_long")
    os.makedirs(out, exist_ok=True)
    tag = f"{a.set}__{a.bench}__" + "_".join(f"{k}{v}" for k, v in sorted(inp.items())
                                             if v != it.default_inputs()[k])
    ck, log = os.path.join(out, tag + ".pkl"), os.path.join(out, tag + ".txt")
    st, n, last_out, last_change = it.init_state(), 0, None, 0
    if os.path.exists(ck):
        st, n, last_out, last_change = pickle.load(open(ck, "rb"))
        print(f"resuming at cycle {n}")
    cin = {k: (v, None) for k, v in inp.items()}
    keys = it.output_keys
    t0, every = time.time(), int(a.every)
    while n < a.cycles:
        it.cycle(st, dict(cin), [])
        n += 1
        o = tuple(st.v[x][0] for x in keys)
        if o != last_out:
            last_out, last_change = o, n
        if n % every == 0:
            pickle.dump((st, n, last_out, last_change), open(ck, "wb"))
            line = f"cycle {n:>11d} ({n * it.dt / 3.6e6:7.2f} h)  outputs last changed in cycle " \
                   f"{last_change:>11d}  " + " ".join(f"{k}={v!r}" for k, v in zip(keys, o))
            print(line + f"   [{time.time() - t0:.0f} s]", flush=True)
            open(log, "a").write(line + "\n")


if __name__ == "__main__":
    main()
