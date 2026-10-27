"""Export benchmark programs + generated tests as a TwinCAT 3 PLC project for differential
validation of the interpreter against a real TwinCAT runtime.

Output (validation/, inside the repo so the Windows side can see it):
  validation/plc/POUs/*.TcPOU, DUTs/*.TcDUT, GVLs/*.TcGVL   -> "Add existing item" in XAE
  validation/tests.json                                    -> driven by tools/tc_validate.py
  validation/expected/<id>.json                            -> interpreter outputs per cycle

Design: every unit under test (UUT) becomes a FUNCTION_BLOCK; a generated driver FB per UUT
replays a test (input segments x repeat counts) one segment row per PLC cycle and logs all
observable outputs every cycle into GVL_STCV.aLog. Before each test the UUT instance is reset
by MEMCPY from a never-called pristine instance and all GVLs are restored from a snapshot.

usage: python tools/tcexport.py [--sets own tc app uptime] [--cap 6000] [--per-program 6]
"""
import argparse
import json
import os
import re
import shutil
import sys
import uuid

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
from stconcolic.parser import split_source, parse_program, reachable  # noqa: E402
from stconcolic.interp import Interp, REAL_TYPES  # noqa: E402
from run_eval import bench_files, RAW  # noqa: E402

OUT = os.path.join(HERE, "validation")
ENGINES = ["accel", "statepool", "unroll", "freeq"]
MAXI_MIN, MAXO_MIN = 4, 4

# PLC clock functions, implemented with the task's distributed-clock time (100 ns units)
CLOCK_POUS = {
    # relative to the start of the current test (GVL_STCV.nClockBase, latched by MAIN), so
    # the first test cycle reads 10 ms exactly like the interpreter's clock
    "T_PLC_MS": ("FUNCTION T_PLC_MS : DWORD\nVAR\nEND_VAR\n",
                 "T_PLC_MS := LINT_TO_DWORD(_TaskInfo[GETCURTASKINDEXEX()].DcTaskTime / 10000"
                 " - GVL_STCV.nClockBase);\n"),
    "T_PLC_US": ("FUNCTION T_PLC_US : DWORD\nVAR\nEND_VAR\n",
                 "T_PLC_US := LINT_TO_DWORD(_TaskInfo[GETCURTASKINDEXEX()].DcTaskTime / 10"
                 " - GVL_STCV.nClockBase * 1000);\n"),
}


def guid(name=None):
    """Deterministic per object name, so re-exports keep stable Ids in XAE."""
    return "{" + str(uuid.uuid5(uuid.NAMESPACE_URL, "stconcolic/" + (name or str(uuid.uuid4())))) + "}"


def xml_pou(name, decl, impl):
    return ('<?xml version="1.0" encoding="utf-8"?>\n'
            '<TcPlcObject Version="1.1.0.1" ProductVersion="3.1.4024.12">\n'
            f'  <POU Name="{name}" Id="{guid(name)}" SpecialFunc="None">\n'
            f'    <Declaration><![CDATA[{decl.strip()}\n]]></Declaration>\n'
            '    <Implementation>\n'
            f'      <ST><![CDATA[{impl.strip()}\n]]></ST>\n'
            '    </Implementation>\n'
            '  </POU>\n</TcPlcObject>\n')


def xml_dut(name, decl):
    return ('<?xml version="1.0" encoding="utf-8"?>\n'
            '<TcPlcObject Version="1.1.0.1" ProductVersion="3.1.4024.12">\n'
            f'  <DUT Name="{name}" Id="{guid(name)}">\n'
            f'    <Declaration><![CDATA[{decl.strip()}\n]]></Declaration>\n'
            '  </DUT>\n</TcPlcObject>\n')


def xml_gvl(name, decl):
    return ('<?xml version="1.0" encoding="utf-8"?>\n'
            '<TcPlcObject Version="1.1.0.1" ProductVersion="3.1.4024.12">\n'
            f'  <GVL Name="{name}" Id="{guid(name)}">\n'
            f'    <Declaration><![CDATA[{decl.strip()}\n]]></Declaration>\n'
            '  </GVL>\n</TcPlcObject>\n')


def tc_impl(text):
    """Our dialect -> TwinCAT: drop the '@' marks of symbolic CASE labels."""
    return re.sub(r"@(?=[A-Za-z_])", "", text)


def strip_oop(decl):
    """Interfaces/properties are not exported: drop IMPLEMENTS clauses."""
    return re.sub(r"(?i)\s+IMPLEMENTS\s+[\w\s,.]+?(?=\n|\(\*|//|VAR)", "", decl, count=1)


def move_at_inputs(decl):
    """`x AT %I* : T;` inside VAR blocks -> VAR_INPUT (so the test driver can set them)."""
    moved = []

    def rep(m):
        moved.append(f"    {m.group(1)} : {m.group(2)};")
        return ""
    decl2 = re.sub(r"(?im)^\s*(\w+)\s+AT\s+%I\S*\s*:\s*([^;]+);[^\n]*\n?", rep, decl)
    if not moved:
        return decl
    block = "VAR_INPUT\n" + "\n".join(moved) + "\nEND_VAR\n"
    m = re.search(r"(?im)^\s*(VAR_INPUT|VAR_OUTPUT|VAR)\b", decl2)
    pos = m.start() if m else len(decl2)
    return decl2[:pos] + block + decl2[pos:]


def harness_args(impl):
    m = re.search(r"UUT\s*\((.*?)\)\s*;", impl, re.S)
    args = {}
    for a in m.group(1).split(","):
        if ":=" in a:
            k, v = a.split(":=", 1)
            args[k.strip().upper()] = v.strip()
    return args


class Unit:
    """One benchmark prepared for export."""

    def __init__(self, idx, setname, bench, path):
        self.idx, self.set, self.bench = idx, setname, bench
        src = open(path, encoding="utf-8", errors="replace").read()
        prog = parse_program(src)
        items = {(k, n): (k, n, t, d, i) for k, n, t, d, i in split_source(src)}
        lib = prog.library
        keep = reachable(prog, lib)
        self.items = []          # (kind, name, our_text_for_parse, decl, impl)
        # IEC identifiers must not contain consecutive underscores (e.g. OSCAT's _RMP_B)
        uutname = re.sub(r"_+", "_", f"U{idx}_{prog.name}")[:60]
        self.fbname = uutname
        types_needed = set()
        for (k, n), it in items.items():
            if k in ("TYPE", "GVL"):
                continue
            if n not in keep:
                continue
            if n == prog.name:
                continue
            decl = it[3]
            if k == "FUNCTION_BLOCK":
                decl = move_at_inputs(strip_oop(decl))
            self.items.append((k, n, decl + it[4] + f"\nEND_{k}\n", decl, it[4]))
        uk, un, ut, ud, ui = items[(prog.kind, prog.name)]
        if prog.name.startswith("APP_") and prog.name[4:] in lib:
            inner = lib[prog.name[4:]]
            targs = harness_args(ui)
            inner_decl = next(x[3] for x in self.items if x[1] == inner.name)
            ins = re.findall(r"(?is)VAR_INPUT(.*?)END_VAR", inner_decl)
            decls = re.findall(r"(?m)^\s*(\w+(?:\s*,\s*\w+)*)\s*:\s*([^;:=]+?)\s*(?::=[^;]*)?;", "\n".join(ins))
            inputs = []
            for names, typ in decls:
                for nm in names.split(","):
                    inputs.append((nm.strip().upper(), typ.strip().upper()))
            inouts = [(d.name, d.type) for d in inner.vars if d.kind == "VAR_IN_OUT"]
            outs = [(d.name, d.type) for d in inner.outputs()]
            call = []
            harness_in = []
            for nm, typ in inputs:
                if nm in targs and typ == "TIME":
                    call.append(f"{nm} := {targs[nm]}")
                else:
                    call.append(f"{nm} := {nm}")
                    harness_in.append((nm, typ))
            # VAR_IN_OUT parameters are references: pass a persistent harness variable
            call += [f"{nm} := IO_{nm}" for nm, _ in inouts]
            decl = (f"FUNCTION_BLOCK {uutname}\nVAR_INPUT\n" +
                    "".join(f"    {n} : {t};\n" for n, t in harness_in) +
                    "END_VAR\nVAR_OUTPUT\n" + "".join(f"    O_{n} : {t};\n" for n, t in outs) +
                    f"END_VAR\nVAR\n    UUT : {inner.name};\n" +
                    "".join(f"    IO_{n} : {t};\n" for n, t in inouts) + "END_VAR\n")
            inout_names = {n for n, _ in inouts}
            impl = f"UUT({', '.join(call)});\n" + "".join(
                f"O_{n} := {'IO_' + n if n in inout_names else 'UUT.' + n};\n" for n, _ in outs)
        else:
            decl = re.sub(r"(?is)^\s*PROGRAM\s+\w+", f"FUNCTION_BLOCK {uutname}", ud, count=1)
            decl = re.sub(r"(?is)^\s*FUNCTION_BLOCK\s+\w+", f"FUNCTION_BLOCK {uutname}", decl, count=1)
            decl = move_at_inputs(decl)
            impl = ui
        self.items.append(("FUNCTION_BLOCK", uutname, decl + impl + "\nEND_FUNCTION_BLOCK\n", decl, impl))
        # referenced types and GVLs (transitively by name)
        texts = " ".join(x[2] for x in self.items).upper()
        self.types, self.gvls = [], []
        changed = True
        while changed:
            changed = False
            for (k, n), it in items.items():
                if k == "TYPE" and n not in [x[1] for x in self.types]:
                    names = n.split(",")
                    if any(re.search(rf"\b{re.escape(x)}\b", texts) for x in names):
                        self.types.append(it)
                        texts += " " + it[2].upper()
                        changed = True
                if k == "GVL" and n not in [x[1] for x in self.gvls]:
                    if re.search(rf"\b{re.escape(n)}\b", texts) or any(
                            re.search(rf"\b{re.escape(v)}\b", texts) for v in
                            re.findall(r"(?m)^\s*(\w+)\s*(?:AT\s+\S+\s*)?:", it[2].upper())):
                        self.gvls.append(it)
                        changed = True
        # our-dialect program text for the interpreter (same semantics as the export)
        ours = "\n".join(t[2] for t in self.types) + "\n" + "\n".join(g[2] for g in self.gvls) + "\n"
        ours += "\n".join(x[2] for x in self.items) + f"\n(* UUT {uutname} *)\n"
        self.src = ours
        self.prog = parse_program(ours)
        self.it = Interp(self.prog)
        self.inputs = [(d.name, self.it.base_type(d.type)) for d in self.it.inputs]
        self.outputs = [(k, self.it.base_type(self.it.types.get(k))) for k in self.it.output_keys]
        self.clock = set(self.it.clock_used)
        bad = [n for n, _ in self.inputs if "." in n and n.split(".")[0] not in self.it.tt.gvls]
        if bad:
            raise ValueError(f"unsupported nested inputs {bad}")

    # ---------------------------------------------------------------- driver code
    def in_expr(self, j, typ):
        v = f"GVL_STCV.aSegIn[nBase + {j}]"
        if typ == "BOOL":
            return f"({v} <> 0)"
        if typ == "LREAL":
            return v
        if typ == "REAL":
            return f"LREAL_TO_REAL({v})"
        if typ == "TIME":
            return f"UDINT_TO_TIME(LREAL_TO_UDINT({v}))"
        if typ in self.it.tt.enums:
            return f"TO_INT({v})"
        return f"LREAL_TO_{typ}({v})"

    def out_expr(self, path, typ):
        if typ == "BOOL":
            return f"SEL({path}, 0.0, 1.0)"
        if typ == "LREAL":
            return path
        if typ == "TIME":
            return f"UDINT_TO_LREAL(TIME_TO_UDINT({path}))"
        if typ in REAL_TYPES:
            return f"{typ}_TO_LREAL({path})"
        if typ in self.it.tt.enums or typ is None:
            return f"TO_LREAL({path})"
        return f"{typ}_TO_LREAL({path})"

    def driver(self):
        name = f"FB_STCV_DRV_{self.idx}"
        args, pre = [], []
        for j, (n, t) in enumerate(self.inputs):
            if "." in n:
                pre.append(f"    {n} := {self.in_expr(j, t)};")
            else:
                args.append(f"{n} := {self.in_expr(j, t)}")
        logs = []
        for j, (k, t) in enumerate(self.outputs):
            path = k if "." in k and k.split(".")[0] in self.it.tt.gvls else f"fbUut.{k}"
            logs.append(f"        GVL_STCV.aLog[nOut + {j}] := {self.out_expr(path, t)};")
        decl = (f"FUNCTION_BLOCK {name}\nVAR\n    fbUut  : {self.fbname};\n"
                f"    fbInit : {self.fbname};   // never called: pristine initial state\n"
                "    nSeg, nRep, nCyc, nBase, nOut : UDINT;\n"
                "    bExc : BOOL;\n    exc : __SYSTEM.ExceptionCode;\nEND_VAR\n")
        impl = f"""// replay one test on {self.set}:{self.bench}
IF GVL_STCV.bStart AND NOT GVL_STCV.bBusy THEN
    MEMCPY(destAddr := ADR(fbUut), srcAddr := ADR(fbInit), n := SIZEOF(fbUut));
    nSeg := 0; nRep := 0; nCyc := 0;
    GVL_STCV.nExcCycle := 16#FFFFFFFF;
    GVL_STCV.bStart := FALSE; GVL_STCV.bDone := FALSE; GVL_STCV.bBusy := TRUE;
    RETURN;
END_IF
IF GVL_STCV.bBusy THEN
    IF nSeg < GVL_STCV.nSegs AND nCyc < GVL_STCV.MAXLOG THEN
        nBase := nSeg * GVL_STCV.MAXI;
{chr(10).join(pre)}
        // runtime exceptions (e.g. division by zero) end the test instead of stopping the PLC
        bExc := FALSE;
        __TRY
            fbUut({', '.join(args)});
        __CATCH(exc)
            bExc := TRUE;
        __ENDTRY
        IF bExc THEN
            GVL_STCV.nExcCycle := nCyc;
            GVL_STCV.nExcCode := exc;
            GVL_STCV.nCycles := nCyc;
            GVL_STCV.bBusy := FALSE;
            GVL_STCV.bDone := TRUE;
            RETURN;
        END_IF
        nOut := nCyc * GVL_STCV.MAXO;
{chr(10).join(logs)}
        nCyc := nCyc + 1;
        nRep := nRep + 1;
        IF nRep >= GVL_STCV.aSegRep[nSeg] THEN
            nSeg := nSeg + 1;
            nRep := 0;
        END_IF
    ELSE
        GVL_STCV.nCycles := nCyc;
        GVL_STCV.bBusy := FALSE;
        GVL_STCV.bDone := TRUE;
    END_IF
END_IF
"""
        return name, decl, impl


def select_tests(u, cap, per_program):
    seen, tests = set(), []
    for e in ENGINES:
        f = os.path.join(RAW, f"{u.set}__{u.bench}__{e}__s0.json")
        if not os.path.exists(f):
            continue
        suite = json.load(open(f)).get("suite", [])
        suite.sort(key=lambda t: -sum(r for _, r in t))     # longest (deepest) first
        for t in suite:
            segs = [({k.replace("UUT.", "", 1) if k.startswith("UUT.") else k: v for k, v in i.items()}, int(r))
                    for i, r in t]
            n = sum(r for _, r in segs)
            if n > cap or n == 0:
                continue
            key = json.dumps(segs, sort_keys=True)
            if key in seen:
                continue
            seen.add(key)
            tests.append((e, segs))
    # round-robin across engines so every engine's suite is represented
    out, by = [], {}
    for e, t in tests:
        by.setdefault(e, []).append(t)
    while len(out) < per_program and any(by.values()):
        for e in ENGINES:
            if by.get(e) and len(out) < per_program:
                out.append((e, by[e].pop(0)))
    return out


def expected_outputs(u, segs):
    it = Interp(u.prog)
    st = it.init_state()
    rows = []
    defaults = it.default_inputs()
    for inp, rep in segs:
        full = dict(defaults)
        full.update({k: v for k, v in inp.items() if k in full})
        cin = {k: (v, None) for k, v in full.items()}
        for _ in range(rep):
            it.cycle(st, dict(cin), [])
            if it.div0:          # the PLC raises an exception in this cycle
                return {"rows": rows, "crash": len(rows)}
            rows.append([_num(st.v[k][0]) for k, _ in u.outputs])
    return {"rows": rows, "crash": None}


def _num(v):
    if isinstance(v, bool):
        return 1.0 if v else 0.0
    return float(v)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--sets", nargs="*", default=["own", "tc", "uptime", "app"])
    ap.add_argument("--cap", type=int, default=6000, help="max cycles per test (60 s at 10 ms)")
    ap.add_argument("--per-program", type=int, default=6)
    ap.add_argument("--reuse-tests", help="tests.json whose tests are kept (only expected outputs and PLC files are regenerated)")
    a = ap.parse_args()
    if os.path.exists(OUT):
        for d in ("plc", "expected"):          # keep validation/results (runtime logs)
            shutil.rmtree(os.path.join(OUT, d), ignore_errors=True)
    for d in ("plc/POUs", "plc/DUTs", "plc/GVLs", "expected"):
        os.makedirs(os.path.join(OUT, d), exist_ok=True)
    units, skipped = [], {}
    idx = 0
    for s in a.sets:
        for f in bench_files(s):
            b = os.path.basename(f)[:-3]
            idx += 1
            try:
                units.append(Unit(idx, s, b, f))
            except Exception as ex:
                skipped[f"{s}:{b}"] = f"{type(ex).__name__}: {ex}"
    maxi = max([MAXI_MIN] + [len(u.inputs) for u in units])
    maxo = max([MAXO_MIN] + [len(u.outputs) for u in units])
    # ---- POUs / DUTs / GVLs (deduplicated by name)
    written = {}

    def emit(kind, name, content):
        sub = {"POU": "POUs", "DUT": "DUTs", "GVL": "GVLs"}[kind]
        ext = {"POU": "TcPOU", "DUT": "TcDUT", "GVL": "TcGVL"}[kind]
        if name in written:
            if written[name] != content.split("Id=")[0]:
                pass   # same name from another benchmark: keep the first definition
            return
        written[name] = content.split("Id=")[0]
        open(os.path.join(OUT, "plc", sub, f"{name}.{ext}"), "w", encoding="utf-8").write(content)

    gvl_vars = {}
    for u in units:
        for k, n, text, decl, impl in u.types:
            body = re.sub(r"(?is)^\s*TYPE\s+", "TYPE ", text)
            emit("DUT", n.split(",")[0], xml_dut(n.split(",")[0], body))
        for k, n, text, decl, impl in u.gvls:
            inner = re.sub(r"(?is)^\s*GLOBAL_LIST\s+\w+", "", text)
            inner = re.sub(r"(?is)END_GLOBAL_LIST\s*$", "", inner)
            emit("GVL", n, xml_gvl(n, inner))
            for vb in re.findall(r"(?is)VAR_GLOBAL(?!\s+CONSTANT)(.*?)END_VAR", inner):
                for m in re.finditer(r"(?m)^\s*(\w+)\s*(?:AT\s+\S+\s*)?:\s*([^;:=]+?)\s*(?::=[^;]*)?;", vb):
                    gvl_vars.setdefault(n, {})[m.group(1)] = m.group(2).strip()
        for k, n, text, decl, impl in u.items:
            emit("POU", n, xml_pou(n, decl, tc_impl(impl)))
        for c in u.clock:
            if c in CLOCK_POUS:
                emit("POU", c, xml_pou(c, *CLOCK_POUS[c]))
    # snapshot GVLs for restoring global state between tests
    snap_decl, snap_take, snap_restore = [], [], []
    for g, vars_ in sorted(gvl_vars.items()):
        sn = f"GVL_STCV_SNAP_{g}"[:60]
        decl = "{attribute 'qualified_only'}\nVAR_GLOBAL\n" + "".join(
            f"    {v} : {t};\n" for v, t in vars_.items()) + "END_VAR\n"
        emit("GVL", sn, xml_gvl(sn, decl))
        for v in vars_:
            snap_take.append(f"    MEMCPY(destAddr := ADR({sn}.{v}), srcAddr := ADR({g}.{v}), n := SIZEOF({g}.{v}));")
            snap_restore.append(f"    MEMCPY(destAddr := ADR({g}.{v}), srcAddr := ADR({sn}.{v}), n := SIZEOF({g}.{v}));")
    stcv = f"""{{attribute 'qualified_only'}}
VAR_GLOBAL CONSTANT
    MAXI   : UDINT := {maxi};      // inputs per segment row
    MAXO   : UDINT := {maxo};      // outputs per logged cycle
    MAXSEG : UDINT := {a.cap};
    MAXLOG : UDINT := {a.cap};
END_VAR
VAR_GLOBAL
    nUut    : INT;              // which unit under test (see validation/tests.json)
    bStart  : BOOL;             // set by the host; cleared when the test starts
    bBusy   : BOOL;
    bDone   : BOOL;
    nSegs   : UDINT;
    nCycles : UDINT;
    nClockBase : LINT;          // ms; T_PLC_MS/T_PLC_US are relative to the test start
    nExcCycle : UDINT := 16#FFFFFFFF;   // cycle of a runtime exception (none = 16#FFFFFFFF)
    nExcCode  : __SYSTEM.ExceptionCode;
    aSegRep : ARRAY[0..MAXSEG-1] OF UDINT;
    aSegIn  : ARRAY[0..MAXSEG*MAXI-1] OF LREAL;
    aLog    : ARRAY[0..MAXLOG*MAXO-1] OF LREAL;
END_VAR
"""
    emit("GVL", "GVL_STCV", xml_gvl("GVL_STCV", stcv))
    cases, insts = [], []
    for u in units:
        name, decl, impl = u.driver()
        emit("POU", name, xml_pou(name, decl, impl))
        insts.append(f"    fbDrv{u.idx} : {name};")
        cases.append(f"{u.idx}: fbDrv{u.idx}();")
    main_decl = "PROGRAM MAIN\nVAR\n    bSnap : BOOL;\n" + "\n".join(insts) + "\nEND_VAR\n"
    main_impl = ("// stconcolic differential validation driver (generated)\n"
                 "IF NOT bSnap THEN\n" + "\n".join(snap_take) + "\n    bSnap := TRUE;\nEND_IF\n"
                 "IF GVL_STCV.bStart AND NOT GVL_STCV.bBusy THEN\n" + "\n".join(snap_restore) +
                 "\n    GVL_STCV.nClockBase := _TaskInfo[GETCURTASKINDEXEX()].DcTaskTime / 10000;\nEND_IF\n"
                 "CASE GVL_STCV.nUut OF\n" + "\n".join(cases) + "\nEND_CASE\n")
    emit("POU", "MAIN", xml_pou("MAIN", main_decl, main_impl))
    # ---- tests + expected outputs
    tests = []
    reuse = None
    if a.reuse_tests:
        reuse = {}
        for t in json.load(open(a.reuse_tests))["tests"]:
            reuse.setdefault((t["set"], t["bench"]), []).append(t)
    for u in units:
        if reuse is not None:
            for t in reuse.get((u.set, u.bench), []):
                segs = [(dict(zip(t["inputs"], row)), rep) for row, rep in t["segments"]]
                for seg, _ in segs:
                    for n, typ in u.inputs:
                        if typ == "BOOL":
                            seg[n] = bool(seg[n])
                        elif typ not in ("REAL", "LREAL"):
                            seg[n] = int(seg[n])
                t = dict(t, uut=u.idx, outputs=[k for k, _ in u.outputs])
                tests.append(t)
                json.dump(expected_outputs(u, segs), open(os.path.join(OUT, "expected", f"{t['id']}.json"), "w"))
            continue
        for e, segs in select_tests(u, a.cap, a.per_program):
            tid = f"{u.idx:03d}_{u.set}_{u.bench}_{e}_{len(tests)}"
            names = [n for n, _ in u.inputs]
            dflt = u.it.default_inputs()
            rows = [[_num(seg.get(n, dflt[n])) for n in names] for seg, _ in segs]
            tests.append({"id": tid, "uut": u.idx, "set": u.set, "bench": u.bench, "engine": e,
                          "inputs": names, "outputs": [k for k, _ in u.outputs],
                          "segments": [[r, rep] for r, (_, rep) in zip(rows, segs)],
                          "cycles": sum(rep for _, rep in segs)})
            exp = expected_outputs(u, segs)
            json.dump(exp, open(os.path.join(OUT, "expected", f"{tid}.json"), "w"))
    meta = {"maxi": maxi, "maxo": maxo, "cap": a.cap, "dt_ms": 10,
            "units": [{"idx": u.idx, "set": u.set, "bench": u.bench, "fb": u.fbname,
                       "inputs": u.inputs, "outputs": u.outputs, "clock": sorted(u.clock)} for u in units],
            "skipped": skipped, "tests": tests}
    json.dump(meta, open(os.path.join(OUT, "tests.json"), "w"), indent=1)
    tot = sum(t["cycles"] for t in tests)
    print(f"{len(units)} units, {len(tests)} tests, {tot} cycles = {tot / 100 / 60:.1f} min at 10 ms; "
          f"MAXI={maxi} MAXO={maxo}; files: {len(written)}")
    for k, v in skipped.items():
        print("  skipped", k, v)


if __name__ == "__main__":
    main()
