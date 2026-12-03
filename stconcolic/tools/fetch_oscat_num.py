"""Extract OSCAT BASIC function blocks that integrate REAL values over time (integrators,
PI/PID controllers, meters, ramps) into external/oscat_num/, each wrapped in a PROGRAM so
that VAR_IN_OUT accumulators are program state (as in a real project) instead of inputs.
Used by `tools/bug_hunt.py --set num --fp` (REAL accumulator stalls).

usage: python tools/fetch_oscat_num.py        (after tools/fetch_oscat.py)
"""
import os
import random
import re
import sys

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "tools"))
from fetch_oscat import fetch, split_pous, deps, EXT  # noqa: E402
from stconcolic.parser import parse_program  # noqa: E402
from stconcolic.interp import Interp  # noqa: E402

OUT = os.path.join(EXT, "oscat_num")
NAMES = ["FT_INT", "FT_INT2", "FT_PI", "FT_PID", "FT_PIDW", "FT_PIW", "FT_PIWL", "FT_PT2",
         "INTEGRATE", "METER", "SRAMP", "FT_AVG", "FILTER_WAV", "FT_PD", "FT_PDT1",
         "FT_IMP", "FT_DERIV", "CTRL_PI", "CTRL_PID", "CTRL_PWM", "FLOW_METER", "ONTIME"]


def main():
    src = fetch()
    pous = split_pous(src)
    # TYPE declarations (e.g. REAL2, OSCAT's double-REAL) are not POUs: add the ones used
    types = {m.group(1).upper(): m.group(0)
             for m in re.finditer(r"(?ms)^TYPE\s+(\w+)\s*:.*?^END_TYPE\b", src)}
    os.makedirs(OUT, exist_ok=True)
    for name in NAMES:
        if name not in pous or not pous[name].upper().startswith("FUNCTION_BLOCK"):
            print(f"  {name:12s} not a function block in this OSCAT version")
            continue
        full = "\n\n".join([pous[x] for x in deps(name, pous)] + [pous[name]]) + "\n"
        used = [t for n, t in types.items() if re.search(rf"\b{n}\b", full, re.I)]
        full = "\n\n".join(used + [full])
        try:
            fb = parse_program(full, name)
            ins = [d for d in fb.vars if d.kind == "VAR_INPUT"]
            ios = [d for d in fb.vars if d.kind == "VAR_IN_OUT"]
            outs = [d for d in fb.vars if d.kind == "VAR_OUTPUT"]
            lines = [f"PROGRAM NUM_{name}", "VAR_INPUT"]
            lines += [f"    {d.name} : {d.type}{' := ' + _lit(d) if d.init is not None else ''};"
                      for d in ins]
            lines += ["END_VAR", "VAR_OUTPUT"]
            lines += [f"    O_{d.name} : {d.type};" for d in outs + ios]
            lines += ["END_VAR", "VAR", f"    UUT : {name};"]
            lines += [f"    S_{d.name} : {d.type};" for d in ios]
            lines += ["END_VAR"]
            args = [f"{d.name} := {d.name}" for d in ins] + [f"{d.name} := S_{d.name}" for d in ios]
            lines += [f"UUT({', '.join(args)});"]
            lines += [f"O_{d.name} := UUT.{d.name};" for d in outs]
            lines += [f"O_{d.name} := S_{d.name};" for d in ios]
            lines += ["END_PROGRAM", ""]
            text = full + "\n" + "\n".join(lines)
            prog = parse_program(text, f"NUM_{name}")
            it = Interp(prog)
            rnd = random.Random(0)
            st = it.init_state()
            inp = {k: (v, None) for k, v in it.default_inputs().items()}
            for c in range(300):
                if c >= 50:
                    for vd in it.inputs:
                        if vd.type == "BOOL":
                            inp[vd.name] = (rnd.random() < 0.5, None)
                        elif vd.type in ("REAL", "LREAL"):
                            inp[vd.name] = (rnd.uniform(-100, 100), None)
                        else:
                            inp[vd.name] = (rnd.randint(0, 2000), None)
                it.cycle(st, dict(inp), [])
        except Exception as e:
            print(f"  {name:12s} unsupported: {type(e).__name__}: {str(e).splitlines()[0][:90] if str(e) else ''}")
            continue
        with open(os.path.join(OUT, f"{name}.st"), "w") as f:
            f.write(text)
        print(f"  {name:12s} ok ({text.count(chr(10))} lines)")


def _lit(d):
    """Source text of a declared initial value (the harness input keeps the FB's default)."""
    e = d.init
    if isinstance(e, tuple) and e and e[0] == "num":
        v = e[1]
        if isinstance(v, bool):
            return "TRUE" if v else "FALSE"
        return repr(v)
    if isinstance(e, tuple) and e and e[0] == "neg" and e[1][0] == "num":
        return "-" + repr(e[1][1])
    raise ValueError(f"initial value of {d.name}")


if __name__ == "__main__":
    main()
