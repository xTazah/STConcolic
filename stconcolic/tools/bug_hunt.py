"""Hunt for integer overflows and divisions by zero in real code (OSCAT, TwinCAT projects).

Runs the accelerated engine in hunting mode (every possible overflow / division by zero is a
solver target), then re-executes each witness cycle by cycle (no acceleration) to confirm the
event, and records the source line, the kind of event, the inputs that matter and the
simulated uptime needed. Output: results/bughunt/<set>__<bench>.json (resumable).

usage: python tools/bug_hunt.py --set app [--seconds 20] [--jobs 2] [--limit N]
       python tools/bug_hunt.py --report
"""
import argparse
import glob
import json
import os
import sys
import time
from multiprocessing import Pool

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
from stconcolic.parser import parse_file  # noqa: E402
from stconcolic.engines import SegmentConcolic  # noqa: E402
from run_eval import bench_files, bench_path  # noqa: E402

OUT = os.path.join(HERE, "results", "bughunt")
CONFIRM_MAX = 300_000      # naive replay limit; longer witnesses are confirmed with fast-forward


def confirm(prog, test, key):
    """Re-execute a witness without acceleration and check the overflow event happens."""
    e = SegmentConcolic(prog, seconds=0)
    e.it.hunt_overflows = False
    total = sum(r for _, r in test)
    if total <= CONFIRM_MAX:
        st = e.it.init_state()
        for inp, rep in test:
            cin = {n: (v, None) for n, v in inp.items()}
            for _ in range(rep):
                rec = []
                e.it.cycle(st, dict(cin), rec)
                if any(b == key and o for b, o, *_ in rec):
                    return "naive"
        return "not-reproduced"
    # very long witnesses: accelerated concrete execution (sound under the convexity check)
    cov = set()
    st = e.it.init_state()
    groups = []
    for k, (inp, rep) in enumerate(test):
        cin = {n: (v, None) for n, v in inp.items()}
        st = e._run_cycles(st, cin, k, rep, groups, cov, len(groups))
    return "accelerated" if (key, True) in cov else "not-reproduced"


def _occurs(prog, test, key):
    e = SegmentConcolic(prog, seconds=0)
    cov, groups = set(), []
    st = e.it.init_state()
    for k, (inp, rep) in enumerate(test):
        cin = {n: (v, None) for n, v in inp.items()}
        st = e._run_cycles(st, cin, k, rep, groups, cov, len(groups))
        if (key, True) in cov:
            return True
    return False


def _prefix(test, n):
    out = []
    for inp, rep in test:
        if n <= 0:
            break
        out.append((inp, min(rep, n)))
        n -= rep
    return out


def minimize(prog, test, key):
    """Shortest prefix of the witness on which the event happens (accelerated binary search;
    'happened by cycle n' is monotone in n)."""
    lo, hi = 0, sum(r for _, r in test)
    if not _occurs(prog, test, key):
        return test
    while hi - lo > 1:
        mid = (lo + hi) // 2
        if _occurs(prog, _prefix(test, mid), key):
            hi = mid
        else:
            lo = mid
    return _prefix(test, hi)


def hunt(args):
    setname, bench, seconds = args
    path = bench_path(setname, bench)
    prog = parse_file(path)
    src = open(path, encoding="utf-8", errors="replace").read().splitlines()
    e = SegmentConcolic(prog, seconds=seconds, seed=0)
    e.it.hunt_overflows = True
    e.validate_seconds = 0
    t0 = time.time()
    r = e.run()
    found = []
    for (key, outcome), test in e.witness.items():
        if not (isinstance(key, tuple) and key[0] == "OV" and outcome):
            continue
        line, kind = key[1].split(":")
        if kind == "unsigned-":
            continue
        test = minimize(prog, test, key)
        cycles = sum(rep for _, rep in test)
        status = confirm(prog, test, key)
        found.append({
            "line": int(line), "kind": kind, "source": src[int(line) - 1].strip() if int(line) else "",
            "found_after_s": e.overflows.get(key[1]), "cycles": cycles,
            "uptime_h": cycles * 0.01 / 3600, "confirmed": status,
            "test": [[{k: v for k, v in i.items()}, rep] for i, rep in test],
        })
    res = {"set": setname, "bench": bench, "seconds": seconds, "wall": time.time() - t0,
           "coverage": [r["covered"], r["total"]], "findings": found}
    os.makedirs(OUT, exist_ok=True)
    json.dump(res, open(os.path.join(OUT, f"{setname}__{bench}.json"), "w"), default=str)
    return f"{setname}:{bench:24s} findings={len(found)} " + \
        " ".join(f"L{f['line']}:{f['kind']}({f['confirmed'][0]})" for f in found)


def report():
    rows = []
    for f in sorted(glob.glob(os.path.join(OUT, "*.json"))):
        r = json.load(open(f))
        for x in r["findings"]:
            rows.append((r["set"], r["bench"], x))
    print(f"{len(rows)} confirmed/unconfirmed events in "
          f"{len({(s, b) for s, b, _ in rows})} programs")
    for s, b, x in rows:
        print(f"{s}:{b:22s} L{x['line']:<4d} {x['kind']:9s} {x['confirmed']:15s} "
              f"uptime {x['uptime_h']:10.3f} h  | {x['source'][:70]}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--set", default="app")
    ap.add_argument("--seconds", type=float, default=20)
    ap.add_argument("--jobs", type=int, default=2)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--report", action="store_true")
    a = ap.parse_args()
    if a.report:
        report()
        return
    benches = [os.path.basename(f)[:-3] for f in bench_files(a.set)]
    todo = [(a.set, b, a.seconds) for b in benches
            if not os.path.exists(os.path.join(OUT, f"{a.set}__{b}.json"))]
    if a.limit:
        todo = todo[:a.limit]
    with Pool(a.jobs) as p:
        for line in p.imap_unordered(hunt, todo):
            print(line, flush=True)


if __name__ == "__main__":
    main()
