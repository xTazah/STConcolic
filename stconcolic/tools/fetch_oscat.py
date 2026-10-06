"""Download OSCAT BASIC (RuSTy port) and extract timer/clock-based function blocks as
stand-alone benchmark files (unit under test last, dependencies first).

The OSCAT library has its own license, so the extracted files go to external/ (git-ignored).

usage: python tools/fetch_oscat.py            -> external/oscat/*.st + external/oscat/index.json
"""
import json
import os
import re
import subprocess
import sys
import traceback

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
from stconcolic.parser import parse_program  # noqa: E402
from stconcolic.interp import Interp  # noqa: E402

EXT = os.path.join(HERE, "external")
SRC = os.path.join(EXT, "oscat-src")
OUT = os.path.join(EXT, "oscat")
EXCLUDE = {"DCF77": "calls DAY_OF_WEEK/SET_DT, not available in the RuSTy port"}
TIMING = re.compile(r"\b(TON|TOF|TP|T_PLC_MS|T_PLC_US)\b", re.I)


def fetch():
    if not os.path.exists(os.path.join(SRC, "oscat.st")):
        os.makedirs(EXT, exist_ok=True)
        subprocess.run(["git", "clone", "--depth", "1", "https://github.com/PLC-lang/oscat.git", SRC],
                       check=True)
    return open(os.path.join(SRC, "oscat.st"), encoding="utf-8", errors="replace").read()


def split_pous(src):
    pous = {}
    for m in re.finditer(r"(?ms)^(FUNCTION_BLOCK|FUNCTION)\s+(\w+).*?^END_\1\b", src):
        pous[m.group(2).upper()] = m.group(0)
    return pous


def deps(name, pous, seen=None):
    seen = seen if seen is not None else []
    body = re.sub(r"\(\*.*?\*\)", "", pous[name], flags=re.S)
    called = set(x.upper() for x in re.findall(r"\b([A-Za-z_]\w*)\s*\(", body))
    typed = set(x.upper() for x in re.findall(r":\s*([A-Za-z_]\w*)\s*[;:]", body))
    for c in sorted((called | typed) - {name}):
        if c in pous and c not in seen and c not in ("T_PLC_MS", "T_PLC_US"):
            deps(c, pous, seen)
            if c not in seen:
                seen.append(c)
    return seen


APP = os.path.join(EXT, "oscat_app")
DURATIONS = ["T#5s", "T#30s", "T#2m", "T#10m"]


def make_app_harnesses(index):
    """'Application' variant: wrap each FB in a PROGRAM that fixes every TIME parameter to a
    realistic constant (as in a configured plant), passing all other inputs through. This is
    how library FBs appear in real projects, and it is where long waits arise."""
    os.makedirs(APP, exist_ok=True)
    made = 0
    for name, info in sorted(index.items()):
        if info["status"] != "ok":
            continue
        full = open(os.path.join(OUT, f"{name}.st")).read()
        prog = parse_program(full, name)
        tins = [d for d in prog.inputs() if d.type == "TIME"]
        if not tins:
            continue
        others = [d for d in prog.inputs() if d.type != "TIME"]
        outs = [d for d in prog.outputs()]
        args = []
        for i, d in enumerate(tins):
            args.append(f"{d.name} := {DURATIONS[(len(name) + i) % len(DURATIONS)]}")
        args += [f"{d.name} := {d.name}" for d in others]
        lines = [f"PROGRAM APP_{name}", "VAR_INPUT"]
        lines += [f"    {d.name} : {d.type};" for d in others]
        lines += ["END_VAR", "VAR_OUTPUT"]
        lines += [f"    O_{d.name} : {d.type};" for d in outs]
        lines += ["END_VAR", "VAR", f"    UUT : {name};", "END_VAR",
                  f"UUT({', '.join(args)});"]
        lines += [f"O_{d.name} := UUT.{d.name};" for d in outs]
        lines += ["END_PROGRAM", ""]
        with open(os.path.join(APP, f"{name}.st"), "w") as f:
            f.write(full + "\n" + "\n".join(lines))
        made += 1
    print(f"{made} application harnesses (TIME parameters fixed to {DURATIONS})")


def main():
    src = fetch()
    pous = split_pous(src)
    os.makedirs(OUT, exist_ok=True)
    index = {}
    for name, text in sorted(pous.items()):
        if not text.upper().startswith("FUNCTION_BLOCK") or not TIMING.search(text):
            continue
        d = deps(name, pous)
        full = "\n\n".join([pous[x] for x in d] + [text]) + "\n"
        status = "ok"
        if name in EXCLUDE:
            index[name] = {"deps": d, "status": "excluded: " + EXCLUDE[name], "loc": full.count("\n")}
            continue
        try:
            prog = parse_program(full, name)
            it = Interp(prog)
            import random
            rnd = random.Random(0)
            st = it.init_state()
            inp = {k: (v, None) for k, v in it.default_inputs().items()}
            for c in range(400):   # smoke test incl. random inputs: drop FBs we cannot run
                if c >= 50:
                    for vd in it.inputs:
                        if vd.type == "BOOL":
                            inp[vd.name] = (rnd.random() < 0.5, None)
                        elif vd.type in ("REAL", "LREAL"):
                            inp[vd.name] = (rnd.uniform(-100, 100), None)
                        else:
                            inp[vd.name] = (rnd.randint(0, 2000), None)
                it.cycle(st, dict(inp), [])
            if not prog.branch_lines:
                status = "no-branches"
        except Exception as e:  # unsupported construct
            status = f"unsupported: {type(e).__name__}: {str(e).splitlines()[0][:80] if str(e) else ''}"
        index[name] = {"deps": d, "status": status, "loc": full.count("\n")}
        if status == "ok":
            with open(os.path.join(OUT, f"{name}.st"), "w") as f:
                f.write(full)
    json.dump(index, open(os.path.join(OUT, "index.json"), "w"), indent=1)
    make_app_harnesses(index)
    ok = [n for n, v in index.items() if v["status"] == "ok"]
    print(f"{len(index)} timing FBs, {len(ok)} usable")
    for n, v in sorted(index.items()):
        if v["status"] != "ok":
            print(f"  {n:14s} {v['status']}")


if __name__ == "__main__":
    main()
