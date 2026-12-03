"""Summary of the longer-budget run (results/raw_long) next to the regular budget: mean
branch coverage at 30 s and at the end of the long budget, and the per-program comparison
of ours with each baseline at the end (exact Mann-Whitney U, p < 0.05). Also prints the
uptime table (incl. afl_long / afl_huge). Writes results/summary/review.txt.

usage: python tools/review_summary.py
"""
import glob
import json
import os
import sys

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
from stats import compare  # noqa: E402
import analysis  # noqa: E402

LONG = os.environ.get("STC_RAW_LONG", os.path.join(HERE, "results", "raw_long"))
ENG = ["accel", "statepool", "afl_seg"]


def cov_at(r, t):
    n = 0
    for ts, c in r.get("log") or []:
        if ts <= t:
            n = c
        else:
            break
    return n


def main():
    rows = {}
    for f in glob.glob(os.path.join(LONG, "*.json")):
        r = json.load(open(f))
        if "error" in r:
            continue
        rows.setdefault((r["set"], r["bench"]), {}).setdefault(r["engine"], []).append(r)
    out = []
    if rows:
        budget = max(r["seconds"] for d in rows.values() for rs in d.values() for r in rs)
        out.append(f"== longer budget ({budget:.0f} s per run), results/raw_long ==")
        for s in sorted({k[0] for k in rows}):
            progs = {b: d for (s2, b), d in rows.items() if s2 == s and all(e in d for e in ENG)}
            if not progs:
                continue
            seeds = min(len(d[e]) for d in progs.values() for e in ENG)
            out.append(f"set {s}: {len(progs)} programs x {seeds} seeds")
            for e in ENG:
                tot = sum(r["total"] for d in progs.values() for r in d[e])
                c30 = sum(cov_at(r, 30) for d in progs.values() for r in d[e])
                cend = sum(r["covered"] for d in progs.values() for r in d[e])
                out.append(f"  {e:10s} coverage at 30 s {100 * c30 / tot:5.1f}%   at {budget:.0f} s "
                           f"{100 * cend / tot:5.1f}%")
            for e in ENG[1:]:
                h = {"win": 0, "tie": 0, "loss": 0}
                for d in progs.values():
                    res, _, _ = compare([r["covered"] for r in d["accel"]], [r["covered"] for r in d[e]])
                    h[res] += 1
                out.append(f"  ours vs {e:9s} at {budget:.0f} s: {h}")
            for b, d in sorted(progs.items()):
                out.append(f"    {b:34s} " + "  ".join(
                    f"{e}={sum(r['covered'] for r in d[e]) / len(d[e]):5.1f}" for e in ENG)
                    + f"  /{d['accel'][0]['total']}")
    u = analysis.uptime_table()
    if u:
        out.append(u)
    text = "\n".join(out)
    print(text)
    os.makedirs(os.path.join(HERE, "results", "summary"), exist_ok=True)
    open(os.path.join(HERE, "results", "summary", "review.txt"), "w").write(text + "\n")


if __name__ == "__main__":
    main()
