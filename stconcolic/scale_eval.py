"""Timer-scaling experiment: multiply every TIME literal of a benchmark by a factor and
measure time-to-full-coverage per engine.

usage: python scale_eval.py --bench tank_fill --scales 0.1 1 10 --seconds 60
"""
import argparse, json, os, re, sys, time
from multiprocessing import Pool
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from stconcolic.parser import parse_program, parse_time_literal  # noqa
from stconcolic.engines import ENGINES  # noqa

OUT = os.path.join(HERE, "results", os.environ.get("SCALE_OUT", "scaling"))


def scaled_source(src, factor):
    def rep(m):
        ms = max(10, int(round(parse_time_literal(m.group(0)) * factor)))
        return f"T#{ms}ms"
    return re.sub(r"\b(?:T|TIME)#[0-9a-zA-Z_.]+", rep, src, flags=re.I)


def job(a):
    bench, factor, engine, seconds, variant = a
    src = open(os.path.join(HERE, "bench", bench + ".st")).read()
    prog = parse_program(scaled_source(src, factor))
    e = ENGINES[engine](prog, seconds=seconds)
    if engine == "statepool":
        e.hold_inputs = (variant == "hold")
    if hasattr(e, "validate_max"):
        e.validate_max = 300_000
    t = time.time()
    r = e.run()
    r.update(bench=bench, factor=factor, variant=variant, wall=time.time() - t, seconds=seconds)
    name = f"{bench}__x{factor}__{engine}{'_' + variant if variant else ''}.json"
    json.dump(r, open(os.path.join(OUT, name), "w"), default=str)
    t_last = r["log"][-2][0] if len(r["log"]) > 1 else 0
    return f"{bench} x{factor:<6} {engine:9s} {variant:5s} cov={r['covered']}/{r['total']} last_gain@{t_last:.1f}s maxcyc={r['max_test_cycles']}"


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--bench", default="tank_fill")
    ap.add_argument("--scales", nargs="+", type=float, default=[0.1, 1, 10, 100])
    ap.add_argument("--engines", nargs="+", default=["accel", "statepool:hold", "statepool:fresh"])
    ap.add_argument("--seconds", type=float, default=60)
    ap.add_argument("--jobs", type=int, default=2)
    a = ap.parse_args()
    os.makedirs(OUT, exist_ok=True)
    todo = []
    for f in a.scales:
        for e in a.engines:
            eng, _, var = e.partition(":")
            todo.append((a.bench, f, eng, a.seconds, var))
    with Pool(a.jobs) as p:
        for line in p.imap_unordered(job, todo):
            print(line, flush=True)
