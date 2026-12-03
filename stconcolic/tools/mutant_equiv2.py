"""Phase 2 of the equivalent-mutant analysis: for each mutant that survived random testing
(results/mutation/equiv_<set>.json), generate tests *for the mutant* with our engine
(accel and accel_nolasso, `--seconds` each) and compare the outputs of original and mutant
on them. Mutants still surviving are candidates for manual inspection. Updates the json with
"killed_by_mutant_tests"; resumable.

usage: python tools/mutant_equiv2.py --set own --seconds 10 [--limit N]
"""
import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
from stconcolic.parser import parse_file  # noqa: E402
from stconcolic.engines import SegmentConcolic, AccelNoLasso  # noqa: E402
from stconcolic.mutate import mutants  # noqa: E402
from run_eval import bench_path  # noqa: E402

MAXC = 30_000


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--set", default="own")
    ap.add_argument("--seconds", type=float, default=10)
    ap.add_argument("--limit", type=int, default=0)
    a = ap.parse_args()
    fn = os.path.join(HERE, "results", "mutation", f"equiv_{a.set}.json")
    rows = json.load(open(fn))
    todo = [r for r in rows if r["killed_by_random_test"] is None and "killed_by_mutant_tests" not in r]
    if a.limit:
        todo = todo[:a.limit]
    cache = {}
    for r in todo:
        b = r["bench"]
        if b not in cache:
            p = parse_file(bench_path(a.set, b))
            cache[b] = (p, mutants(p, limit=40))
        prog, muts = cache[b]
        mprog = muts[r["mutant"]][1]
        killed = False
        for cls in (SegmentConcolic, AccelNoLasso):
            e = cls(mprog, seconds=a.seconds, seed=0)
            e.validate_max = 0
            e.validate_seconds = 0
            try:
                res = e.run()
            except Exception as ex:
                killed = f"crash {type(ex).__name__}"
                break
            ro, rm = SegmentConcolic(prog, seconds=0), SegmentConcolic(mprog, seconds=0)
            for t in res["suite"]:
                t = [(dict(i), int(n)) for i, n in t]
                o, m = ro.trace_outputs(t, MAXC), rm.trace_outputs(t, MAXC)
                if any(o[k] != m[k] for k in o.keys() & m.keys()):
                    killed = cls.name
                    break
            if killed:
                break
        r["killed_by_mutant_tests"] = killed
        print(f"{b} #{r['mutant']} {r['op']}: {'killed (' + str(killed) + ')' if killed else 'survives'}",
              flush=True)
        json.dump(rows, open(fn, "w"), indent=1, default=str)
    left = [r for r in rows if r["killed_by_random_test"] is None and not r.get("killed_by_mutant_tests")]
    pend = [r for r in rows if r["killed_by_random_test"] is None and "killed_by_mutant_tests" not in r]
    print(f"survivors so far {len(left)} (pending {len(pend)})")
    txt = [f"{r['bench']} #{r['mutant']} {r['op']} at {r['where']}\n   orig:    {r['orig']}\n"
           f"   mutated: {r['mutated']}" for r in left if "killed_by_mutant_tests" in r]
    open(fn[:-5] + "_survivors.txt", "w").write("\n".join(txt) + "\n")


if __name__ == "__main__":
    main()
