"""Aggregate results/raw (all seeds) + results/mutation into the README tables.

Per benchmark, engines are compared on final branch coverage over seeds with an exact
two-sided Mann-Whitney U test (alpha = 0.05) and the Vargha-Delaney A12 effect size.

usage: python analysis.py [--set own app tc uptime lib] [--detail] [--out results/summary]
"""
import argparse
import glob
import json
import os
import re
import statistics as stt
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from run_eval import load_all, bench_path  # noqa: E402
from stats import compare  # noqa: E402

ENG = ["accel", "accel_nolasso", "unroll", "statepool", "freeq", "afl_seg", "afl_cyc"]
BASE = ["accel_nolasso", "unroll", "statepool", "freeq", "afl_seg", "afl_cyc"]


def t_reach(r, n):
    for t, c in r["log"]:
        if c >= n:
            return t
    return None


def med(xs):
    return stt.median(xs) if xs else float("nan")


def coverage_table(setname, detail=False):
    rows = load_all(setname)
    rows = {k: d for k, d in rows.items() if all(e in d and d[e] for e in ENG)}
    if not rows:
        return None
    n = len(rows)
    seeds = min(len(d[e]) for d in rows.values() for e in ENG)
    cov = {e: 0.0 for e in ENG}
    tot = 0
    best = {e: 0 for e in ENG}
    h2h = {b: {"win": 0, "tie": 0, "loss": 0} for b in BASE}
    a12s = {b: [] for b in BASE}
    speed = []
    lines = []
    for (s, b), d in sorted(rows.items()):
        means = {e: stt.mean(r["covered"] for r in d[e]) for e in ENG}
        total = d["accel"][0]["total"]
        tot += total
        for e in ENG:
            cov[e] += means[e]
        top = max(means.values())
        for e in ENG:
            if abs(means[e] - top) < 1e-9:
                best[e] += 1
        cells = []
        for bl in BASE:
            res, p, a = compare([r["covered"] for r in d["accel"]], [r["covered"] for r in d[bl]])
            h2h[bl][res] += 1
            a12s[bl].append(a)
            cells.append(f"{bl}:{res[0].upper()}(A={a:.2f})")
        # time to the best coverage that accel and statepool both reach in all seeds
        common = min(min(r["covered"] for r in d["accel"]), min(r["covered"] for r in d["statepool"]))
        ta = [t_reach(r, common) for r in d["accel"]]
        tp = [t_reach(r, common) for r in d["statepool"]]
        if common == top and None not in ta + tp:
            speed.append((med(tp) + 1e-3) / (med(ta) + 1e-3))
        lines.append(f"   {b:34s} max={total:3d} " + " ".join(f"{e}={means[e]:5.1f}" for e in ENG)
                     + "  " + " ".join(cells))
    out = [f"\n== set {setname}: {n} programs x {seeds} seeds ==",
           f"{'engine':10s} {'mean branch cov':>15s} {'#best (mean)':>13s}"]
    for e in ENG:
        out.append(f"{e:10s} {cov[e] / max(tot, 1):15.1%} {best[e]:13d}")
    for bl in BASE:
        out.append(f"accel vs {bl:9s}: {h2h[bl]}  (significant at p<0.05; median A12 = "
                   f"{med(a12s[bl]):.2f})")
    if speed:
        speed.sort()
        out.append(f"median time-to-coverage speedup accel/statepool (both reach the max): "
                   f"{speed[len(speed) // 2]:.1f}x over {len(speed)} programs")
    vf = sum(len(r.get("validation_failures") or []) for d in rows.values() for r in d["accel"])
    vs = sum(r.get("validated") or 0 for d in rows.values() for r in d["accel"])
    out.append(f"accel ground-truth replay: {vs} witnesses validated, {vf} failures")
    if detail:
        out += lines
    return "\n".join(out)


def uptime_table():
    from stconcolic.parser import parse_file
    rows = load_all("uptime")
    if not rows:
        return None
    extra = sorted({e for d in rows.values() for e in d} - set(ENG))
    out = ["\n== long-uptime overflow bugs (5 seeds, 30 s CPU each) ==",
           "per engine: seeds that reached the BUG branch (real replay) / seeds; "
           "median time to the first (non-subtraction) overflow"]
    for (s, b), d in sorted(rows.items()):
        path = bench_path("uptime", b)
        src = open(path).read().splitlines()
        bug_line = next(i + 1 for i, l in enumerate(src) if "BUG" in l)
        prog = parse_file(path)
        bug_bid = max((bid for bid, ln in prog.branch_lines.items() if ln < bug_line),
                      key=lambda x: prog.branch_lines[x])
        cells = []
        for e in ENG + extra:
            runs = d.get(e, [])
            if not runs:
                cells.append("-")
                continue
            hits = sum(1 for r in runs if [bug_bid, True] in r.get("covered_set", []))
            times = []
            for r in runs:
                ov = [v for k, v in (r.get("overflows") or {}).items() if not k.endswith("unsigned-")]
                if ov:
                    times.append(min(ov))
            depth = max(r["max_test_cycles"] for r in runs)
            cells.append(f"{e}: bug {hits}/{len(runs)}"
                         + (f", overflow {len(times)}/{len(runs)} (median {med(times):.1f}s)" if times else "")
                         + f", deepest test {depth:.2e} cycles")
        out.append(f"{b}:\n    " + "\n    ".join(cells))
    return "\n".join(out)


def fp_table():
    """REAL accumulator study (set fp): seeds in which an engine reaches a stall, the time
    to the first one, mean branch coverage and the deepest test."""
    rows = {}
    for f in sorted(glob.glob(os.path.join(HERE, "results", "raw", "fp__*.json"))):
        r = json.load(open(f))
        rows.setdefault(r["bench"], {}).setdefault(r["engine"], []).append(r)
    if not rows:
        return None
    order = ["accel_fp", "accel", "accel_nolasso", "unroll", "statepool", "freeq",
             "afl_long", "afl_seg", "afl_cyc"]
    out = ["\n== REAL accumulator stalls (set fp) ==",
           "per engine: seeds with a stall event / seeds (median time), mean branch coverage, "
           "deepest test"]
    for b, d in sorted(rows.items()):
        cells = []
        for e in [x for x in order if x in d] + sorted(set(d) - set(order)):
            runs = d[e]
            times = [min(v for k, v in r["overflows"].items() if k.endswith(":stall"))
                     for r in runs
                     if any(k.endswith(":stall") for k in (r.get("overflows") or {}))]
            cov = sum(r["covered"] for r in runs) / len(runs)
            depth = max(r.get("max_test_cycles", 0) for r in runs)
            cells.append(f"{e:13s} stall {len(times)}/{len(runs)}"
                         + (f" (median {med(times):.2f}s)" if times else "            ")
                         + f"  cov {cov:.1f}/{runs[0]['total']}  deepest {depth:.2e} cycles")
        out.append(f"{b}:\n    " + "\n    ".join(cells))
    return "\n".join(out)


def mutation_table(setname):
    files = sorted(glob.glob(os.path.join(HERE, "results", "mutation", f"{setname}__*.json")))
    if not files:
        return None
    tot = {e: 0 for e in ENG}
    n = anyk = 0
    for f in files:
        r = json.load(open(f))
        n += r["n_mutants"]
        anyk += len(r["killed_by_any"])
        for e in ENG:
            if e in r["engines"]:
                tot[e] += len(r["engines"][e]["killed"])
    out = [f"mutation ({len(files)} programs, {n} mutants, {anyk} killed by some suite; seed-0 suites):"]
    seen = set()
    for f in files:
        seen |= set(json.load(open(f))["engines"])
    for e in [x for x in ENG if x in seen]:
        out.append(f"  {e:10s} killed {tot[e]:4d}  score {tot[e] / max(n, 1):6.1%}  "
                   f"relative {tot[e] / max(anyk, 1):6.1%}")
    return "\n".join(out)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--set", nargs="*", default=["own", "app", "tc"])
    ap.add_argument("--detail", action="store_true")
    ap.add_argument("--out")
    a = ap.parse_args()
    parts = []
    for s in a.set:
        t = coverage_table(s, a.detail)
        if t:
            parts.append(t)
        m = mutation_table(s)
        if m:
            parts.append(m)
    u = uptime_table()
    if u:
        parts.append(u)
    u = fp_table()
    if u:
        parts.append(u)
    text = "\n".join(parts)
    print(text)
    if a.out:
        os.makedirs(a.out, exist_ok=True)
        open(os.path.join(a.out, "tables.txt"), "w").write(text + "\n")
