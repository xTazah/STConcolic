"""Differential check of the C backend against the interpreter: random record streams are
run through the C program (branch outcomes logged via BR) and through the interpreter."""
import os, random, subprocess, sys, tempfile, glob
HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
from stconcolic.parser import parse_file
from stconcolic.cgen import CGen, decode, Unsupported
from stconcolic.engines import SegmentConcolic

BRLOG = r'''
#include <stdio.h>
static unsigned char brseen[1<<16][2];
static int br_log(int id, int c) { c = c != 0; if (!brseen[id][c]) { brseen[id][c] = 1; fprintf(stderr, "%d %d\n", id, c); } return c; }
#define BR(id, c) br_log(id, (c))
'''

def check(path, n_inputs=20, seed=0):
    prog = parse_file(path)
    g = CGen(prog)
    code, layout, recsz = g.generate(segmented=True, cap=200000)
    d = tempfile.mkdtemp()
    c = os.path.join(d, "p.c")
    open(c, "w").write(BRLOG + code)
    exe = os.path.join(d, "p")
    r = subprocess.run(["gcc", "-O1", "-o", exe, c, "-lm"], capture_output=True, text=True)
    if r.returncode:
        return "compile-error", r.stderr[:800]
    rnd = random.Random(seed)
    eng = SegmentConcolic(prog, seconds=0)
    bad = 0
    for i in range(n_inputs):
        recs = rnd.randint(1, 8)
        data = bytearray()
        for _ in range(recs):
            data += rnd.choice([1, 2, 3, 50, 700, 3100, 6001]).to_bytes(4, "little")
            for _, _, nb in layout:
                data += bytes(rnd.choice([0, 1, 2, 255, rnd.randrange(256)]) for _ in range(nb))
        out = subprocess.run([exe], input=bytes(data), capture_output=True)
        cov_c = {tuple(map(int, l.split())) for l in out.stderr.decode().split("\n") if l.strip()}
        segs = decode(bytes(data), layout, True, 200000)
        if not segs:
            continue
        cov_i = {(b, int(o)) for (b, o) in eng.concrete_coverage(segs)}
        if cov_c != cov_i:
            bad += 1
            if bad == 1:
                first = (sorted(cov_c - cov_i)[:5], sorted(cov_i - cov_c)[:5])
    return ("ok" if not bad else f"mismatch {bad}/{n_inputs}"), (first if bad else "")

if __name__ == "__main__":
    files = sys.argv[1:] or sorted(glob.glob(os.path.join(HERE, "bench", "*.st")))
    for f in files:
        try:
            res, info = check(f)
        except Unsupported as ex:
            res, info = "unsupported", str(ex)
        print(f"{os.path.basename(f):40s} {res} {str(info)[:300]}")
