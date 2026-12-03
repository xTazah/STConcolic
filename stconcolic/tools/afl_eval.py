"""Real-tool baseline: AFL (google/AFL 2.57b, afl-gcc instrumentation) on the C translation
(stconcolic.cgen) of every benchmark. Two input encodings:
  afl_cyc  one record = one scan cycle (classic PLC fuzzing, e.g. ICSQuartz-style)
  afl_seg  one record = inputs + a 32-bit repeat count (same expressiveness as our segments)
AFL gets the same CPU budget per run as the other engines (it is single-threaded). Every
queue entry is decoded and replayed in the interpreter, so coverage is measured exactly
like for the other engines (ground truth = interpreter replay; the C backend is checked
against the interpreter by tools/cgen_check.py). Results go to results/raw like run_eval.

usage: python tools/afl_eval.py --set own --seconds 30 --seeds 0 1 2 3 4 [--limit N]
env:   AFL_DIR (default /tmp/afl)
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from multiprocessing import Pool

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
from stconcolic.parser import parse_file  # noqa: E402
from stconcolic.cgen import CGen, decode  # noqa: E402
from stconcolic.engines import SegmentConcolic  # noqa: E402
from run_eval import bench_files, bench_path, raw_name, RAW  # noqa: E402

AFL = os.environ.get("AFL_DIR", "/tmp/afl")
# afl_long: like afl_seg but with executions of up to 10^8 cycles (about 1 s each), so that
# the fuzzer is not excluded from day-scale behaviour by construction (used for set fp)
CAP = {"afl_seg": 1_000_000, "afl_cyc": 100_000, "afl_long": 100_000_000,
       "afl_huge": 1_000_000_000}   # afl_huge: up to 1e9 cycles (~5 s) per execution
REPLAY_CAP = 100_000   # executed (non-skipped) cycles replayed per queue entry


def run_one(args):
    setname, bench, variant, seconds, seed = args
    prog = parse_file(bench_path(setname, bench))
    seg = variant != "afl_cyc"
    work = tempfile.mkdtemp(prefix=f"afl_{bench}_")
    t0 = time.time()
    try:
        g = CGen(prog)
        code, layout, recsz = g.generate(segmented=seg, cap=CAP[variant])
        open(os.path.join(work, "p.c"), "w").write(code)
        env = dict(os.environ, AFL_PATH=AFL, AFL_SKIP_CPUFREQ="1", AFL_NO_UI="1",
                   AFL_I_DONT_CARE_ABOUT_MISSING_CRASHES="1", AFL_NO_AFFINITY="1", AFL_QUIET="1")
        r = subprocess.run([os.path.join(AFL, "afl-gcc"), "-O2", "-o", os.path.join(work, "p"),
                            os.path.join(work, "p.c"), "-lm"], capture_output=True, text=True, env=env)
        if r.returncode:
            raise RuntimeError("compile: " + r.stderr[-300:])
        os.makedirs(os.path.join(work, "in"))
        it = g.it
        dflt = it.default_inputs()
        rec = (2).to_bytes(4, "little") if seg else b""
        for name, typ, n in layout:
            v = dflt[name]
            iv = int(round(v * 1000)) if isinstance(v, float) else int(v)
            rec += (iv % (1 << (8 * n))).to_bytes(n, "little")
        open(os.path.join(work, "in", "seed"), "wb").write(rec if rec else b"\0")
        start = time.time()
        subprocess.run(["timeout", str(seconds), os.path.join(AFL, "afl-fuzz"), "-i", os.path.join(work, "in"),
                        "-o", os.path.join(work, "out"), "-m", "none",
                        "-t", {"afl_long": "5000+", "afl_huge": "30000+"}.get(variant, "1000+"), "--",
                        os.path.join(work, "p")], capture_output=True, env=env)
        # replay queue (+ crashes/hangs) in the interpreter, ordered by discovery time
        files = []
        for sub in ("queue", "crashes", "hangs"):
            d = os.path.join(work, "out", sub)
            if os.path.isdir(d):
                for f in os.listdir(d):
                    p = os.path.join(d, f)
                    if os.path.isfile(p) and not f.startswith("README"):
                        files.append((os.path.getmtime(p) - start, p))
        files.sort()
        eng = SegmentConcolic(prog, seconds=0)
        events, overflows = None, {}
        if setname == "fp":      # stalls count if a queue entry reaches one; exact fast replay
            eng.float_accel = True
            eng.it.fp_events = True
            events = set()
        covered, log, suite, maxcyc = {}, [], [], 0
        for t, p in files:
            segs = decode(open(p, "rb").read(), layout, seg, CAP[variant])
            if not segs:
                continue
            maxcyc = max(maxcyc, sum(r for _, r in segs))
            cov = eng.concrete_coverage(segs, max_executed=REPLAY_CAP, events=events)
            for site in events or ():
                overflows.setdefault(site, max(0.0, t))
            new = [b for b in cov if b not in covered]
            if new:
                for b in new:
                    covered[b] = max(0.0, t)
                log.append((max(0.0, t), len(covered)))
                suite.append([[dict(i), r] for i, r in segs])
        stats = {}
        sf = os.path.join(work, "out", "fuzzer_stats")
        if os.path.exists(sf):
            for line in open(sf):
                k, _, v = line.partition(":")
                stats[k.strip()] = v.strip()
        log.append((float(seconds), len(covered)))
        res = {"engine": variant, "covered": len(covered), "total": prog.n_branch_outcomes,
               "log": log, "tests": len(files), "suite": suite, "max_test_cycles": maxcyc,
               "covered_set": sorted(covered), "execs": stats.get("execs_done"),
               "execs_per_sec": stats.get("execs_per_sec"), "solver_calls": 0,
               "overflows": overflows}
    except Exception as ex:
        res = {"engine": variant, "error": f"{type(ex).__name__}: {ex}", "covered": 0,
               "total": prog.n_branch_outcomes, "log": [], "tests": 0, "max_test_cycles": 0}
    finally:
        shutil.rmtree(work, ignore_errors=True)
    res.update(seconds=seconds, bench=bench, set=setname, seed=seed, wall=time.time() - t0)
    json.dump(res, open(raw_name(setname, bench, variant, seed), "w"), default=str)
    return f"{setname}:{bench:20s} s{seed} {variant:8s} cov={res['covered']:3d}/{res['total']:3d} " \
           f"queue={res['tests']} execs={res.get('execs')} {res.get('error', '')[:80]}"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--set", default="own")
    ap.add_argument("--seconds", type=float, default=30)
    ap.add_argument("--seeds", type=int, nargs="*", default=[0])
    ap.add_argument("--variants", nargs="*", default=["afl_seg", "afl_cyc"])
    ap.add_argument("--bench", nargs="*")
    ap.add_argument("--jobs", type=int, default=2)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--force", action="store_true", help="redo existing results")
    a = ap.parse_args()
    os.makedirs(RAW, exist_ok=True)
    benches = [os.path.basename(f)[:-3] for f in bench_files(a.set)]
    if a.bench:
        benches = [b for b in benches if b in a.bench]
    todo = [(a.set, b, v, a.seconds, s) for s in a.seeds for b in benches for v in a.variants
            if a.force or not os.path.exists(raw_name(a.set, b, v, s))]
    if a.limit:
        todo = todo[:a.limit]
    print(f"{len(todo)} runs", flush=True)
    with Pool(a.jobs) as p:
        for line in p.imap_unordered(run_one, todo):
            print(line, flush=True)


if __name__ == "__main__":
    main()
