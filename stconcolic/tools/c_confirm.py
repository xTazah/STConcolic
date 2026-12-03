"""Independent confirmation of long-uptime witnesses: replay them cycle by cycle (no
acceleration at all) in the compiled C translation and compare with the accelerated
interpreter.

For every finding in the result directory that the bug hunt could only confirm with
acceleration, this tool
  1. compiles the program with the C backend (stconcolic/cgen.py) and a driver that holds
     the witness inputs and executes every single cycle,
  2. compares the complete final state (all variables and FB fields) with the state the
     accelerated interpreter reaches for the same test,
  3. for `stall` findings also checks, in C only, that some REAL variable changed in cycle
     N-1 and no longer changes in cycle N (N = witness length).

usage: python tools/c_confirm.py [--dir results/bughunt_fp] [--max-cycles 2e9] [--kinds stall]
Needs gcc. Writes <dir>/c_confirm.txt.
"""
import argparse
import glob
import json
import math
import os
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
from stconcolic.parser import parse_file  # noqa: E402
from stconcolic.cgen import CGen, Unsupported  # noqa: E402
from stconcolic.engines import SegmentConcolic  # noqa: E402
from run_eval import bench_path  # noqa: E402


def c_lit(v):
    if isinstance(v, bool):
        return "1" if v else "0"
    if isinstance(v, float):
        return f"(double)(float){v.hex()}" if math.isfinite(v) else "0.0"
    return f"{int(v)}LL"


def driver(g, test):
    """C main: naive replay of the segments; tracks the last cycle in which each float
    slot changed and prints the final state."""
    nf = max(1, len(g.fslots))
    segs = []
    for inp, rep in test:
        sets = []
        for n, v in inp.items():
            key = "IN:" + n
            sets.append(f"{g.slot(key)} = {c_lit(v)};")
        segs.append(f"    for (uint64_t r = 0; r < {int(rep)}ULL; r++) {{ {' '.join(sets)} "
                    f"memcpy(prev, F, sizeof F); plc_cycle(); cyc++; "
                    f"for (int i = 0; i < {nf}; i++) if (memcmp(&prev[i], &F[i], sizeof(double))) last[i] = cyc; }}")
    return f"""
static double prev[{nf}];
static uint64_t last[{nf}];
int main(void) {{
    uint64_t cyc = 0;
    plc_init();
{chr(10).join(segs)}
    for (int i = 0; i < {max(1, len(g.slots))}; i++) printf("I %d %lld\\n", i, (long long)I[i]);
    for (int i = 0; i < {nf}; i++) printf("F %d %a %llu\\n", i, F[i], (unsigned long long)last[i]);
    return 0;
}}
"""


def accelerated_state(prog, test):
    e = SegmentConcolic(prog, seconds=0)
    e.float_accel = True
    e.max_exec_per_test = 10 ** 9
    st, groups, cov = e.it.init_state(), [], set()
    for k, (inp, rep) in enumerate(test):
        st = e._run_cycles(st, {n: (v, None) for n, v in inp.items()}, k, rep, groups, cov,
                           len(groups))
    return st, e.n_cycles


def confirm(setname, bench, finding, workdir):
    prog = parse_file(bench_path(setname, bench))
    test = [(dict(i), int(r)) for i, r in finding["test"]]
    n = sum(r for _, r in test)
    g = CGen(prog)
    code, _, _ = g.generate(segmented=True, cap=1)
    src = os.path.join(workdir, f"{setname}__{bench}.c")
    exe = src[:-2]
    open(src, "w").write("#define NO_MAIN\n" + code + driver(g, test))
    r = subprocess.run(["gcc", "-O2", "-o", exe, src, "-lm"], capture_output=True, text=True)
    if r.returncode:
        return "compile-error", r.stderr[:300]
    t0 = time.time()
    out = subprocess.run([exe], capture_output=True, text=True).stdout
    t_c = time.time() - t0
    ci, cf, last = {}, {}, {}
    for line in out.splitlines():
        p = line.split()
        if p[0] == "I":
            ci[int(p[1])] = int(p[2])
        else:
            cf[int(p[1])] = float.fromhex(p[2])
            last[int(p[1])] = int(p[3])
    st, executed = accelerated_state(prog, test)
    diff = []
    for k, (v, _) in st.v.items():
        if k in g.fslots:
            c = cf[g.fslots[k]]
            if not (c == v or (c != c and v != v)):
                diff.append((k, v, c))
        elif k in g.slots and int(v) != ci[g.slots[k]]:
            diff.append((k, v, ci[g.slots[k]]))
    for inst, (_, f) in st.fb.items():
        for fld, (v, _) in f.items():
            key = f"{inst}.{fld}"
            if key in g.slots and int(v) != ci[g.slots[key]]:
                diff.append((key, v, ci[g.slots[key]]))
    info = f"{n} cycles naive in C ({t_c:.1f} s) vs {executed} executed cycles accelerated"
    if diff:
        return "STATE-MISMATCH", info + " " + str(diff[:3])
    if finding["kind"] == "stall":
        inv = {i: k for k, i in g.fslots.items()}
        stalled = [inv[i] for i, c in last.items() if c == n - 1 and not inv[i].startswith("IN:")]
        if not stalled:
            return "state-equal, stall-not-seen", info
        return "confirmed", info + f"; last change of {', '.join(sorted(stalled))} in cycle {n - 1}"
    return "state-equal", info


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", default="results/bughunt_fp")
    ap.add_argument("--max-cycles", type=float, default=2e9)
    ap.add_argument("--kinds", nargs="*", default=["stall"])
    a = ap.parse_args()
    d = os.path.join(HERE, a.dir)
    work = tempfile.mkdtemp()
    lines = []
    for f in sorted(glob.glob(os.path.join(d, "*.json"))):
        r = json.load(open(f))
        for x in r["findings"]:
            if x["kind"] not in a.kinds or x["confirmed"] != "accelerated" \
                    or x["cycles"] > a.max_cycles:
                continue
            try:
                res, info = confirm(r["set"], r["bench"], x, work)
            except Unsupported as ex:
                res, info = "unsupported-by-C-backend", str(ex)
            line = f"{r['set']}:{r['bench']:18s} L{x['line']:<4d} {x['kind']:8s} {res:12s} {info}"
            print(line, flush=True)
            lines.append(line)
    open(os.path.join(d, "c_confirm.txt"), "w").write("\n".join(lines) + "\n")


if __name__ == "__main__":
    main()
