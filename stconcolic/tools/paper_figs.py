"""Figure for the ICLR-format paper: (a) mean branch coverage over time on the own and tc
sets, (b) timer scaling on tank_fill (results/scaling_v2). Writes vector PDF to
../Paper_ICLR/figures/coverage_scaling.pdf.

usage: python tools/paper_figs.py
"""
import glob
import json
import os
import sys

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
from analysis import t_reach  # noqa: E402

R = os.path.join(HERE, "results")
OUT = os.path.join(HERE, "..", "Paper_ICLR", "figures", "coverage_scaling.pdf")
ENG = ["accel", "afl_seg", "statepool", "freeq", "unroll", "afl_cyc"]
LBL = {"accel": "ours", "unroll": "unroll", "statepool": "statepool", "freeq": "freeq",
       "afl_seg": "afl_seg", "afl_cyc": "afl_cyc"}
STY = {"accel": ("k", "-", 2.0), "afl_seg": ("tab:orange", "--", 1.3),
       "statepool": ("tab:blue", "-.", 1.3), "freeq": ("tab:red", ":", 1.3),
       "unroll": ("tab:gray", "-", 1.0), "afl_cyc": ("tab:brown", ":", 1.0)}

plt.rcParams.update({"font.size": 8, "font.family": "serif", "axes.linewidth": 0.6,
                     "legend.fontsize": 7, "pdf.fonttype": 42})


def cov_at(log, t):
    n = 0
    for ts, c in log:
        if ts <= t:
            n = c
        else:
            break
    return n


runs = {}
for f in glob.glob(os.path.join(R, "raw", "*.json")):
    r = json.load(open(f))
    if r.get("set") in ("own", "tc") and r.get("engine") in ENG and "error" not in r:
        runs.setdefault(r["engine"], []).append(r)

fig, (a1, a2) = plt.subplots(1, 2, figsize=(5.5, 2.15))
ts = [0.01 * 1.15 ** i for i in range(80)]
ts = [t for t in ts if t <= 30]
for e in ENG:
    rs = runs.get(e, [])
    if not rs:
        continue
    ys = [100 * sum(cov_at(r["log"], t) for r in rs) / sum(r["total"] for r in rs) for t in ts]
    c, ls, lw = STY[e]
    a1.plot(ts, ys, color=c, ls=ls, lw=lw, label=LBL[e])
a1.set_xscale("log")
a1.set_xlabel("CPU time (s)")
a1.set_ylabel("branch coverage (%)")
a1.set_title("(a) own + tc, 11 programs, 5 seeds", fontsize=8)
a1.set_ylim(0, 100)
h, l = a1.get_legend_handles_labels()
fig.legend(h, l, loc="lower left", ncol=6, frameon=False, handlelength=2.2,
           bbox_to_anchor=(0.02, -0.01), columnspacing=1.0)

pts = {}
for f in glob.glob(os.path.join(R, "scaling_v2", "*.json")):
    r = json.load(open(f))
    key = {"accel": "ours", "statepool": "statepool"}[r["engine"]]
    if r.get("variant"):
        key += " (" + r["variant"] + ")"
    t = t_reach(r, 27)
    pts.setdefault(key, []).append((r["factor"], t, r.get("seconds", 60)))
sty2 = {"ours": ("k", "-", "o"), "statepool (hold)": ("tab:blue", "-.", "s"),
        "statepool (fresh)": ("tab:blue", ":", "^")}
for k, v in sorted(pts.items()):
    v.sort()
    c, ls, m = sty2[k]
    xs = [f for f, _, _ in v]
    ys = [t if t is not None else s for f, t, s in v]
    a2.plot(xs, ys, color=c, ls=ls, marker=m, ms=3.5, lw=1.2, label=k)
    for f, t, s in v:
        if t is None:
            a2.plot([f], [s], marker="x", color="tab:red", ms=5, zorder=5)
a2.axhline(60, color="0.6", lw=0.6)
a2.text(0.12, 63, "budget (x = not reached)", fontsize=6.5, color="0.4")
a2.set_xscale("log")
a2.set_yscale("log")
a2.set_ylim(0.2, 120)
a2.set_xlabel("timer scale factor")
a2.set_ylabel("s to 27/28 outcomes")
a2.set_title("(b) tank_fill, timers scaled", fontsize=8)
a2.legend(loc="center right", frameon=False)
fig.tight_layout(pad=0.3, w_pad=1.0, rect=(0, 0.08, 1, 1))
fig.savefig(OUT)
print("written", OUT)
