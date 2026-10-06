"""Make figures from results/raw and results/scaling."""
import glob, json, os
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

HERE = os.path.dirname(os.path.abspath(__file__))
R = os.path.join(HERE, "results")
COL = {"accel": "tab:green", "unroll": "tab:gray", "statepool": "tab:blue", "freeq": "tab:red"}

# coverage over time per benchmark
rows = {}
for f in glob.glob(os.path.join(R, "raw", "*.json")):
    r = json.load(open(f))
    rows.setdefault(r["bench"], {})[r["engine"]] = r
benches = sorted(rows)
fig, axes = plt.subplots(2, (len(benches) + 1) // 2, figsize=(16, 7))
for ax, b in zip(axes.flat, benches):
    for e, r in rows[b].items():
        xs, ys = [0], [0]
        for t, n in r["log"]:
            xs += [t, t]; ys += [ys[-1], n]
        xs.append(r["seconds"]); ys.append(ys[-1])
        ax.plot(xs, ys, label=e, color=COL[e])
        if e == "freeq":
            ax.axhline(r["claimed"], color=COL[e], ls=":", lw=1)
    ax.set_title(b); ax.set_xlabel("seconds"); ax.set_ylabel("branch outcomes")
    ax.set_xscale("symlog", linthresh=1)
axes.flat[0].legend(fontsize=8)
for ax in list(axes.flat)[len(benches):]:
    ax.axis("off")
fig.suptitle("Real (replayed) branch coverage over time; dotted red = coverage claimed by free-Q abstraction")
fig.tight_layout()
fig.savefig(os.path.join(R, "coverage_over_time.png"), dpi=110)

# scaling
pts = {}
for f in glob.glob(os.path.join(R, "scaling", "*.json")):
    r = json.load(open(f))
    key = r["engine"] + (f" ({r['variant']})" if r.get("variant") else "")
    full = 27
    t = next((t for t, n in r["log"] if n >= full), None)
    pts.setdefault(key, []).append((r["factor"], t, 75 if r["factor"] >= 10 else 50))
fig, ax = plt.subplots(figsize=(6, 4))
for k, v in sorted(pts.items()):
    v.sort()
    xs = [f for f, t, s in v]
    ys = [t if t is not None else s for f, t, s in v]
    ax.plot(xs, ys, marker="o", label=k)
    for f, t, s in v:
        if t is None:
            ax.annotate("timeout", (f, s), fontsize=7, xytext=(3, 3), textcoords="offset points")
ax.set_xscale("log"); ax.set_yscale("log")
ax.set_xlabel("timer scale factor (x1 = 30-60 s timers, 10 ms cycle)")
ax.set_ylabel("seconds to max coverage (27/28)")
ax.set_title("tank_fill: cost vs. timer length")
ax.legend(fontsize=8)
fig.tight_layout()
fig.savefig(os.path.join(R, "scaling_tank_fill.png"), dpi=110)
print("ok")
