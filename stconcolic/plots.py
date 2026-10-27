"""Figures: coverage over time (own set), timer scaling (tank_fill), per-set summary bars."""
import glob, json, os, sys
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from analysis import t_reach  # noqa: E402
R = os.path.join(HERE, "results")
ENG = ["accel", "unroll", "statepool", "freeq", "afl_seg", "afl_cyc"]
COL = {"accel": "tab:green", "unroll": "tab:gray", "statepool": "tab:blue", "freeq": "tab:red",
       "afl_seg": "tab:orange", "afl_cyc": "tab:brown"}
LBL = {"accel": "accel (ours)", "unroll": "unroll", "statepool": "statepool (STAutoTester-like)",
       "freeq": "freeq (SymPLC-like)", "afl_seg": "AFL, segment encoding", "afl_cyc": "AFL, per-cycle encoding"}

raw_all = [json.load(open(f)) for f in glob.glob(os.path.join(R, "raw", "*.json"))]
raw_all = [r for r in raw_all if "error" not in r]
raw = [r for r in raw_all if r.get("seed", 0) == 0]          # seed 0 for time series

# 1) coverage over time, own set
rows = {}
for r in raw:
    if r.get("set") == "own":
        rows.setdefault(r["bench"], {})[r["engine"]] = r
benches = sorted(rows)
fig, axes = plt.subplots(2, (len(benches) + 1) // 2, figsize=(16, 7))
for ax, b in zip(axes.flat, benches):
    for e in ENG:
        r = rows[b].get(e)
        if r is not None and not r.get("log"):
            continue
        if not r:
            continue
        xs, ys = [0], [0]
        for t, n in r["log"]:
            xs += [t, t]; ys += [ys[-1], n]
        xs.append(r["seconds"]); ys.append(ys[-1])
        ax.plot(xs, ys, label=LBL[e], color=COL[e])
        if e == "freeq":
            ax.axhline(r["claimed"], color=COL[e], ls=":", lw=1)
    ax.set_title(b); ax.set_xlabel("seconds"); ax.set_ylabel("branch outcomes")
    ax.set_xscale("symlog", linthresh=1)
axes.flat[0].legend(fontsize=7)
for ax in list(axes.flat)[len(benches):]:
    ax.axis("off")
fig.suptitle("Own benchmarks: real (replayed) branch coverage over time; dotted red = coverage claimed under the free-timer abstraction")
fig.tight_layout()
fig.savefig(os.path.join(R, "coverage_over_time.png"), dpi=110)

# 2) scaling
pts = {}
for f in glob.glob(os.path.join(R, "scaling", "*.json")):
    r = json.load(open(f))
    key = r["engine"] + (f" ({r['variant']})" if r.get("variant") else "")
    t = t_reach(r, 27)
    pts.setdefault(key, []).append((r["factor"], t, r.get("seconds", 60)))
fig, ax = plt.subplots(figsize=(6, 4))
for k, v in sorted(pts.items()):
    v.sort()
    ax.plot([f for f, _, _ in v], [t if t is not None else s for f, t, s in v], marker="o", label=k)
    for f, t, s in v:
        if t is None:
            ax.annotate("timeout", (f, s), fontsize=7, xytext=(3, 3), textcoords="offset points")
ax.set_xscale("log"); ax.set_yscale("log")
ax.set_xlabel("timer scale factor (x1 = 20-60 s timers, 10 ms cycle)")
ax.set_ylabel("seconds to max coverage (27/28)")
ax.set_title("tank_fill: cost vs. timer length")
ax.legend(fontsize=8)
fig.tight_layout()
fig.savefig(os.path.join(R, "scaling_tank_fill.png"), dpi=110)

# 3) per-set summary: branch coverage and mutation score
sets = ["own", "app", "tc"]
cov = {s: {e: [0, 0] for e in ENG} for s in sets}
for r in raw_all:                                            # all seeds: mean coverage
    s = r.get("set")
    if s in cov and r["engine"] in cov[s]:
        cov[s][r["engine"]][0] += r["covered"]
        cov[s][r["engine"]][1] += r["total"]
mut = {s: {e: [0, 0] for e in ENG} for s in sets}
for f in glob.glob(os.path.join(R, "mutation", "*.json")):
    r = json.load(open(f))
    for e in ENG:
        if e in r["engines"]:
            if r["set"] not in mut:
                continue
            mut[r["set"]][e][0] += len(r["engines"][e]["killed"])
            mut[r["set"]][e][1] += r["n_mutants"]
fig, axes = plt.subplots(1, 2, figsize=(11, 3.8))
names = {"own": "own (7)", "app": "OSCAT configured (41)", "tc": "TwinCAT projects (4)"}
w = 0.13
for ai, (title, data) in enumerate([("branch coverage", cov), ("mutation score", mut)]):
    ax = axes[ai]
    ss = [s for s in sets if any(data[s][e][1] for e in ENG)]
    for i, e in enumerate(ENG):
        vals = [data[s][e][0] / data[s][e][1] if data[s][e][1] else 0 for s in ss]
        ax.bar([x + (i - 2.5) * w for x in range(len(ss))], vals, w, label=LBL[e], color=COL[e])
    ax.set_xticks(range(len(ss)))
    ax.set_xticklabels([names[s] for s in ss], fontsize=8)
    ax.set_ylim(0, 1)
    ax.set_title(title)
axes[0].legend(fontsize=7, loc="lower left")
axes[0].set_title("branch coverage (mean of 5 seeds)")
fig.tight_layout()
fig.savefig(os.path.join(R, "summary_by_set.png"), dpi=110)
print("ok")
