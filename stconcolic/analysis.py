"""Aggregate results/raw (+ results/mutation) into the tables used in the README.

usage: python analysis.py [--set own|app|lib]
"""
import argparse
import glob
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from run_eval import load  # noqa: E402
from stconcolic.engines import ENGINES  # noqa: E402

ENG = list(ENGINES)


def t_reach(r, n):
    for t, c in r["log"]:
        if c >= n:
            return t
    return None


def coverage_table(setname):
    rows = load(setname)
    stats = {e: {"cov": 0, "tot": 0, "best": 0, "best_first": 0, "valfail": 0, "errors": 0} for e in ENG}
    head2head = {"win": 0, "tie": 0, "loss": 0}
    speed = []
    n = 0
    lines = []
    for (s, b), d in sorted(rows.items()):
        if any("error" in d.get(e, {}) for e in ENG) or not all(e in d for e in ENG):
            continue
        n += 1
        best = max(d[e]["covered"] for e in ENG)
        first = None
        for e in ENG:
            r = d[e]
            st = stats[e]
            st["cov"] += r["covered"]
            st["tot"] += r["total"]
            if r["covered"] == best:
                st["best"] += 1
            st["valfail"] += len(r.get("validation_failures", []) or [])
        times = {e: t_reach(d[e], best) for e in ENG if d[e]["covered"] == best}
        fastest = min(times, key=lambda e: times[e])
        stats[fastest]["best_first"] += 1
        a, p = d["accel"]["covered"], d["statepool"]["covered"]
        head2head["win" if a > p else "tie" if a == p else "loss"] += 1
        if a == p == best and times.get("accel") is not None and times.get("statepool") is not None:
            speed.append((times["statepool"] + 1e-3) / (times["accel"] + 1e-3))
        lines.append((b, best, {e: d[e]["covered"] for e in ENG}, d["accel"]["total"],
                      d["freeq"].get("claimed")))
    print(f"\n== set {setname}: {n} benchmarks ==")
    print(f"{'engine':10s} {'branch cov':>10s} {'#best':>6s} {'#fastest-to-best':>17s}")
    for e in ENG:
        st = stats[e]
        print(f"{e:10s} {st['cov'] / max(st['tot'], 1):10.1%} {st['best']:6d} {st['best_first']:17d}")
    print(f"accel vs statepool: {head2head}")
    if speed:
        speed.sort()
        print(f"time-to-best speedup accel over statepool when both reach it: "
              f"median {speed[len(speed) // 2]:.1f}x (n={len(speed)})")
    print(f"accel validation failures: {stats['accel']['valfail']}")
    return lines


def mutation_table(setname):
    files = sorted(glob.glob(os.path.join(HERE, "results", "mutation", f"{setname}__*.json")))
    if not files:
        return
    tot = {e: 0 for e in ENG}
    n = anyk = 0
    for f in files:
        r = json.load(open(f))
        n += r["n_mutants"]
        anyk += len(r["killed_by_any"])
        for e in ENG:
            if e in r["engines"]:
                tot[e] += len(r["engines"][e]["killed"])
    print(f"mutation ({len(files)} programs, {n} mutants, {anyk} killed by some suite):")
    for e in ENG:
        print(f"  {e:10s} killed {tot[e]:4d}  score {tot[e] / max(n, 1):6.1%}  "
              f"relative {tot[e] / max(anyk, 1):6.1%}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--set", nargs="*", default=["own", "app"])
    ap.add_argument("--detail", action="store_true")
    a = ap.parse_args()
    for s in a.set:
        lines = coverage_table(s)
        if a.detail:
            for b, best, cov, tot, claimed in lines:
                print(f"   {b:14s} best={best:3d}/{tot:<3d} " +
                      " ".join(f"{e}={cov[e]}" for e in ENG) + f" claimed={claimed}")
        mutation_table(s)
