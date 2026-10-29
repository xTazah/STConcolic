"""Compare real-runtime logs (validation/results) with the interpreter (validation/expected).

Per test: exact per-cycle equality of all observable outputs, otherwise the first
divergence and a classification:
  shift±k   the runtime trace equals the model trace shifted by k cycles from some point on
            (typical for timer/clock rounding);
  diverge   anything else.
usage: python tools/tc_compare.py [--detail]
"""
import argparse
import glob
import json
import os
from collections import Counter, defaultdict

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VAL = os.path.join(HERE, "validation")


def close(a, b):
    return abs(a - b) <= 1e-6 * max(1.0, abs(a), abs(b))


def rows_equal(r1, r2):
    return all(close(x, y) for x, y in zip(r1, r2))


def classify(exp, act):
    n = min(len(exp), len(act))
    first = next((c for c in range(n) if not rows_equal(exp[c], act[c])), None)
    if first is None:
        return ("exact" if len(exp) == len(act) else "length"), None
    for k in (1, -1, 2, -2):
        ok = True
        for c in range(first, n):
            ce = c - k
            if 0 <= ce < len(exp):
                if not rows_equal(exp[ce], act[c]):
                    ok = False
                    break
        if ok:
            return f"shift{k:+d}", first
    return "diverge", first


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--detail", action="store_true")
    a = ap.parse_args()
    meta = json.load(open(os.path.join(VAL, "tests.json")))
    tests = {t["id"]: t for t in meta["tests"]}
    res = defaultdict(Counter)
    total = Counter()
    lines = []
    for f in sorted(glob.glob(os.path.join(VAL, "results", "*.json"))):
        r = json.load(open(f))
        t = tests.get(r["id"])
        if t is None:
            continue
        exp = json.load(open(os.path.join(VAL, "expected", f"{r['id']}.json")))
        crash = None
        if isinstance(exp, dict):
            exp, crash = exp["rows"], exp.get("crash")
        plc_crash = (r.get("exception") or {}).get("cycle")
        kind, first = classify(exp, r["log"])
        if crash is not None or plc_crash is not None:
            if crash == plc_crash and kind == "exact":
                kind = "exact+exception"
            elif crash != plc_crash:
                kind = "exception-mismatch"
                first = min(x for x in (crash, plc_crash) if x is not None)
        res[(t["set"], t["bench"])][kind] += 1
        total[kind] += 1
        if kind != "exact":
            c = first if first is not None else min(len(exp), len(r["log"]))
            diff = ""
            if kind.startswith("exception"):
                diff = f"model exception at {crash}, plc exception at {plc_crash}"
            elif first is not None and c < min(len(exp), len(r["log"])):
                diff = ", ".join(f"{o}: model={exp[c][j]:g} plc={r['log'][c][j]:g}"
                                 for j, o in enumerate(t["outputs"])
                                 if not close(exp[c][j], r["log"][c][j]))
            lines.append(f"  {r['id']}: {kind} at cycle {c} ({diff})")
    n = sum(total.values())
    print(f"{n} tests compared: " + ", ".join(f"{k}={v} ({v / max(n, 1):.0%})" for k, v in total.most_common()))
    for (s, b), c in sorted(res.items()):
        print(f"  {s}:{b:34s} " + " ".join(f"{k}={v}" for k, v in c.items()))
    if a.detail:
        print("\n".join(lines))


if __name__ == "__main__":
    main()
