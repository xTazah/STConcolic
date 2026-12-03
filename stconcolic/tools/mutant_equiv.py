"""Equivalent-mutant analysis for one benchmark set. For every mutant that no engine's suite
kills (results/mutation/<set>__*.json), run differential random testing against the
original: random multi-segment tests with short and long holds (fast-forwarded where exact),
comparing all outputs in every executed cycle. Mutants that survive are listed with the
mutated statement for manual inspection. Writes results/mutation/equiv_<set>.json/.txt.

usage: python tools/mutant_equiv.py --set own [--tests 300]
"""
import argparse
import json
import os
import random
import sys

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
from stconcolic.parser import parse_file  # noqa: E402
from stconcolic.engines import SegmentConcolic  # noqa: E402
from stconcolic.mutate import mutants, subject_of  # noqa: E402
from run_eval import bench_files  # noqa: E402

MAXC = 30_000


def rand_test(e, rng):
    test = []
    for _ in range(rng.randint(1, 8)):
        inp = {}
        for d in e.it.inputs:
            v = e.it.default_inputs()[d.name]
            if isinstance(v, bool):
                inp[d.name] = rng.random() < 0.5
            elif isinstance(v, float):
                inp[d.name] = rng.choice([0.0, 1.0, -1.0, 50.0, 100.0, rng.uniform(-200, 1200)])
            else:
                enum = e.it.tt.enums.get(e.it.base_type(d.type))
                inp[d.name] = rng.choice(list(enum.values())) if enum else \
                    rng.choice([0, 1, 2, 5, 10, 50, 100, 500, 950, 1000, 2000, rng.randint(0, 3000)])
        test.append((inp, rng.choice([1, 2, 3, 10, 100, 500, 2000, 6000, 20000, 100000])))
    return test


def diff(a, b, path="body"):
    """First differing sub-term of two ASTs (for a readable mutant description)."""
    if type(a) is not type(b) or (not isinstance(a, (list, tuple))) or len(a) != len(b):
        return path, a, b
    for i, (x, y) in enumerate(zip(a, b)):
        if x != y:
            return diff(x, y, f"{path}[{i}]")
    return path, a, b


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--set", default="own")
    ap.add_argument("--tests", type=int, default=300)
    ap.add_argument("--bench", nargs="*")
    a = ap.parse_args()
    rng = random.Random(1)
    rows, txt = [], []
    for f in bench_files(a.set):
        b = os.path.basename(f)[:-3]
        if a.bench and b not in a.bench:
            continue
        rng = random.Random(b)
        mf = os.path.join(HERE, "results", "mutation", f"{a.set}__{b}.json")
        if not os.path.exists(mf):
            continue
        res = json.load(open(mf))
        prog = parse_file(f)
        muts = mutants(prog, limit=40)
        alive = [i for i in range(res["n_mutants"]) if i not in set(res["killed_by_any"])]
        orig_e = SegmentConcolic(prog, seconds=0)
        tests = [rand_test(orig_e, rng) for _ in range(a.tests)]
        orig = [orig_e.trace_outputs(t, MAXC) for t in tests]
        subj = subject_of(prog).body
        for mi in alive:
            op, mprog = muts[mi]
            killed = None
            try:
                me = SegmentConcolic(mprog, seconds=0)
                for ti, t in enumerate(tests):
                    out = me.trace_outputs(t, MAXC)
                    o = orig[ti]
                    if any(o[k] != out[k] for k in o.keys() & out.keys()):
                        killed = ti
                        break
            except Exception as ex:
                killed = f"crash {type(ex).__name__}"
            path, x, y = diff(subj, subject_of(mprog).body)
            row = {"bench": b, "mutant": mi, "op": op, "killed_by_random_test": killed,
                   "where": path, "orig": repr(x)[:300], "mutated": repr(y)[:300]}
            rows.append(row)
            if killed is None:
                txt.append(f"{b} #{mi} {op} at {path}\n   orig:    {row['orig']}\n   mutated: {row['mutated']}")
        print(f"{b}: {len(alive)} unkilled by the suites, "
              f"{sum(1 for r in rows if r['bench'] == b and r['killed_by_random_test'] is not None)} "
              f"killed by random testing", flush=True)
    out = os.path.join(HERE, "results", "mutation", f"equiv_{a.set}")
    old = json.load(open(out + ".json")) if os.path.exists(out + ".json") else []
    done = {r["bench"] for r in rows}
    rows = [r for r in old if r["bench"] not in done] + rows
    rows.sort(key=lambda r: (r["bench"], r["mutant"]))
    json.dump(rows, open(out + ".json", "w"), indent=1, default=str)
    txt = [f"{r['bench']} #{r['mutant']} {r['op']} at {r['where']}\n   orig:    {r['orig']}\n"
           f"   mutated: {r['mutated']}" for r in rows if r["killed_by_random_test"] is None]
    open(out + ".txt", "w").write("\n".join(txt) + "\n")
    surv = sum(1 for r in rows if r["killed_by_random_test"] is None)
    print(f"total unkilled {len(rows)}, killed by random testing {len(rows) - surv}, survivors {surv}")


if __name__ == "__main__":
    main()
