"""Generate a TwinCAT check of the REAL accumulator stalls: validation/stall_check/.

The real witnesses need 46-64 h at one addition per 10 ms cycle. The PLC program generated
here performs the same additions in a FOR loop (100,000 per cycle), so the complete
sequence of up to 2.3e7 single-precision additions runs on the real runtime in a few
seconds. It records, per accumulator, the index of the first addition that no longer
changes the value, and the value itself.

Expected numbers (expected.json):
  "tool"     the accelerated interpreter on the equivalent one-addition-per-cycle program
             (REAL operations rounded to single precision one by one, literals kept exact)
  "real_lit" a plain float32 loop in which REAL literals are rounded to single precision
             first (an alternative the compiler may implement); informational

usage: python tools/tc_stall_export.py            then see validation/stall_check/README.md
"""
import json
import os
import sys
import uuid

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
from stconcolic.parser import parse_program  # noqa: E402
from stconcolic.engines import SegmentConcolic  # noqa: E402
from stconcolic.interp import f32  # noqa: E402

OUT = os.path.join(HERE, "validation", "stall_check")

# name -> (declarations, statement, what it mirrors)
CASES = {
    "A": ("", "rA := rA + 0.01;", "bench_fp/run_seconds"),
    "B": ("rF : REAL := 50.0;", "rB := rB + rF * 0.01;", "bench_fp/flow_totalizer"),
    "C": ("rX : REAL := 1.0; rXlast : REAL := 1.0; rK : REAL := -99.0; dwDt : DWORD := 10;",
          "rC := (rX + rXlast) * 0.5E-3 * DWORD_TO_REAL(dwDt) * rK + rC;", "OSCAT INTEGRATE / FT_INT"),
    "D": ("rP : REAL := 1.0; dwDt2 : DWORD := 10;",
          "rD := rD + rP * DWORD_TO_REAL(dwDt2) / 3600000.0;", "bench_fp/energy_meter"),
}


def tool_expected(name):
    decl, stmt, _ = CASES[name]
    src = f"PROGRAM P\nVAR_INPUT\n go : BOOL;\nEND_VAR\nVAR\n r{name} : REAL;\n " \
          + decl.replace("; ", ";\n ") + f"\nEND_VAR\nIF go THEN\n {stmt}\nEND_IF;\nEND_PROGRAM\n"
    prog = parse_program(src)

    def run(n):
        e = SegmentConcolic(prog, seconds=0)
        e.float_accel = True
        e.it.fp_events = True
        e.max_exec_per_test = 10 ** 9
        cov = set()
        st = e._run_cycles(e.it.init_state(), {"GO": (True, None)}, 0, n, [], cov, 0)
        return any(isinstance(b, tuple) and b[1].endswith(":stall") and o for b, o in cov), \
            st.v[f"R{name}"][0]

    lo, hi = 0, 2 ** 27
    assert run(hi)[0], name
    while hi - lo > 1:
        mid = (lo + hi) // 2
        lo, hi = (lo, mid) if run(mid)[0] else (mid, hi)
    return {"stall_add": hi, "value": run(hi)[1]}


def real_lit_expected(name):
    """Plain float32 loop, literals rounded to REAL before use."""
    if name == "A":
        inc = f32(0.01)
    elif name == "B":
        inc = f32(f32(50.0) * f32(0.01))
    elif name == "C":
        inc = f32(f32(f32(f32(1.0 + 1.0) * f32(0.5E-3)) * 10.0) * -99.0)
    else:
        inc = f32(f32(1.0 * 10.0) / 3600000.0)
    x, n = 0.0, 0
    while True:
        n += 1
        y = f32(inc + x) if name == "C" else f32(x + inc)
        if y == x:
            return {"stall_add": n, "value": x}
        x = y


def pou():
    decl = ["PROGRAM PRG_StallCheck", "VAR",
            "    bDone : BOOL;            (* all four accumulators have stalled *)",
            "    nCycles : UDINT;", "    i : DINT;", "    rOld : REAL;",
            "    lrCtl : LREAL;           (* control: the same additions in LREAL *)",
            "    lrOld : LREAL;", "    bCtlMoving : BOOL;"]
    body = ["IF NOT bDone THEN", "    nCycles := nCycles + 1;", "    FOR i := 1 TO 100000 DO"]
    for n, (d, stmt, what) in CASES.items():
        decl += [f"    r{n} : REAL;               (* {what} *)", f"    n{n} : UDINT;",
                 f"    nStall{n} : UDINT;       (* first addition without effect *)"]
        decl += ["    " + x.strip() + ";" for x in d.split(";") if x.strip()]
        body += [f"        IF nStall{n} = 0 THEN", f"            rOld := r{n};",
                 f"            {stmt}", f"            n{n} := n{n} + 1;",
                 f"            IF r{n} = rOld THEN nStall{n} := n{n}; END_IF;", "        END_IF;"]
    body += ["        lrOld := lrCtl;", "        lrCtl := lrCtl + 0.01;",
             "        bCtlMoving := lrCtl <> lrOld;", "    END_FOR;",
             "    bDone := nStallA <> 0 AND nStallB <> 0 AND nStallC <> 0 AND nStallD <> 0;",
             "END_IF;"]
    decl += ["END_VAR"]
    return "\n".join(decl), "\n".join(body)


README = """# TwinCAT check of the REAL accumulator stalls

1. In the validation PLC project (or any PLC project with a 10 ms task), right-click
   `POUs` -> *Add -> Existing Item...* -> `PRG_StallCheck.TcPOU`.
2. Call it from the task: add the line `PRG_StallCheck();` at the top of `MAIN`
   (or add the program to the task under *PlcTask -> Add -> Existing Item*).
3. Build, activate, start. The check finishes after about 3 seconds.
4. On Windows: `py tools\\tc_stall_check.py --ams 199.4.42.250.1.1`
   It prints the PLC numbers next to the expected ones and writes `result.json` here.

Without pyads: log in with XAE and read `nStallA..D`, `rA..D`, `bCtlMoving` from the
online view of `PRG_StallCheck`, then compare with `expected.json`.
"""


def main():
    os.makedirs(OUT, exist_ok=True)
    exp = {}
    for n in CASES:
        exp[n] = {"statement": CASES[n][1], "mirrors": CASES[n][2], "tool": tool_expected(n)}
        print(n, "tool     ", exp[n]["tool"], flush=True)
        exp[n]["real_lit"] = real_lit_expected(n)
        print(n, "real_lit ", exp[n]["real_lit"], flush=True)
    json.dump(exp, open(os.path.join(OUT, "expected.json"), "w"), indent=1)
    decl, body = pou()
    guid = uuid.uuid5(uuid.NAMESPACE_DNS, "stconcolic.PRG_StallCheck")
    xml = f"""<?xml version="1.0" encoding="utf-8"?>
<TcPlcObject Version="1.1.0.1" ProductVersion="3.1.4024.12">
  <POU Name="PRG_StallCheck" Id="{{{guid}}}" SpecialFunc="None">
    <Declaration><![CDATA[{decl}
]]></Declaration>
    <Implementation>
      <ST><![CDATA[{body}
]]></ST>
    </Implementation>
  </POU>
</TcPlcObject>
"""
    open(os.path.join(OUT, "PRG_StallCheck.TcPOU"), "w", newline="\r\n").write(xml)
    open(os.path.join(OUT, "PRG_StallCheck.st"), "w").write(decl + "\n\n" + body + "\n")
    open(os.path.join(OUT, "README.md"), "w").write(README)
    print("written:", OUT)


if __name__ == "__main__":
    main()
