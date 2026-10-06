"""Import TwinCAT 3 PLC projects (.TcPOU / .TcDUT / .TcGVL XML) into stconcolic.

Each POU's Declaration + Implementation CDATA is concatenated into plain ST; DUTs (enums,
structs, aliases) and GVLs are emitted first. Methods and properties are not supported yet:
POUs that call them fail to load and are reported.

usage:
  python tools/tcimport.py <project_dir> --out external/twincat/<name>.st          (library)
  python tools/tcimport.py --fetch         (clone the public projects used in the paper and
                                            write one benchmark per timer-using POU)
"""
import argparse
import os
import re
import subprocess
import sys
import xml.etree.ElementTree as ET

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
from stconcolic.parser import parse_program, parse_library  # noqa: E402
from stconcolic.interp import Interp  # noqa: E402

EXT = os.path.join(HERE, "external")
OUT = os.path.join(EXT, "twincat")

# public TwinCAT projects with permissive licenses (MIT / BSD)
PROJECTS = {
    "conveyor_cell": ("https://github.com/fortuechip-automation/virtual-industrial-automation-cell.git", "MIT"),
    "lcls_general": ("https://github.com/pcdshub/lcls-twincat-general.git", "BSD-3-Clause-LBNL"),
}
END = {"PROGRAM": "END_PROGRAM", "FUNCTION_BLOCK": "END_FUNCTION_BLOCK", "FUNCTION": "END_FUNCTION"}


def _cdata(el):
    return (el.text or "") if el is not None else ""


_LABEL = re.compile(r"^(\s*)([A-Za-z_]\w*(?:\.[A-Za-z_]\w*)?(?:\s*,\s*[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)?)*)(\s*):(?!=)",
                    re.M)


def mark_case_labels(impl):
    """Prefix symbolic CASE labels (E_State.Idle:) with '@' so the LALR parser can tell them
    from statements. Only applied to implementation text (no VAR blocks there)."""
    def rep(m):
        names = [x.strip() for x in m.group(2).split(",")]
        if any(n.upper() in ("ELSE", "END_CASE", "END_IF", "THEN", "DO") for n in names):
            return m.group(0)
        return m.group(1) + ", ".join("@" + n for n in names) + m.group(3) + ":"
    return _LABEL.sub(rep, impl)


def read_project(root):
    """Returns (list of ST chunks, {pou_name: {'kind', 'methods', 'file'}})."""
    duts, gvls, pous, info = [], [], [], {}
    for dirpath, _, files in os.walk(root):
        if "/." in dirpath or "\\." in dirpath:
            continue
        for f in sorted(files):
            path = os.path.join(dirpath, f)
            ext = os.path.splitext(f)[1].lower()
            if ext not in (".tcpou", ".tcdut", ".tcgvl"):
                continue
            try:
                tree = ET.parse(path)
            except ET.ParseError:
                continue
            node = tree.getroot()[0]
            decl = _cdata(node.find("Declaration"))
            if ext == ".tcdut":
                duts.append(decl)
            elif ext == ".tcgvl":
                gvls.append(f"GLOBAL_LIST {node.get('Name')}\n{decl}\nEND_GLOBAL_LIST\n")
            else:
                impl = _cdata(node.find("Implementation/ST"))
                m = re.search(r"\b(PROGRAM|FUNCTION_BLOCK|FUNCTION)\b", decl, re.I)
                if not m:
                    continue
                kind = m.group(1).upper()
                name = node.get("Name").upper()
                methods = [x.get("Name") for x in node.findall("Method")]
                props = [x.get("Name") for x in node.findall("Property")]
                info[name] = {"kind": kind, "methods": methods, "properties": props,
                              "file": os.path.relpath(path, root)}
                pous.append(f"{decl}\n{mark_case_labels(impl)}\n{END[kind]}\n")
    return duts + gvls + pous, info


def loadable_library(chunks):
    """Parse chunk by chunk (one per file) and drop the ones our front end cannot handle."""
    keep, dropped = [], {}
    for c in chunks:
        if not c.strip():
            continue
        try:
            parse_library(c)
            keep.append(c)
        except Exception as e:
            m = re.match(r"\s*\S+\s+(\w+)", c)
            dropped[m.group(1) if m else "?"] = f"{type(e).__name__}"
    return "\n".join(keep), dropped


TIMING = re.compile(r"\b(TON|TOF|TP|T_PLC_MS|T_PLC_US|TIME\(\))\b", re.I)


def fetch():
    os.makedirs(OUT, exist_ok=True)
    report = []
    for proj, (url, lic) in PROJECTS.items():
        src = os.path.join(EXT, "tc-src", proj)
        if not os.path.exists(src):
            subprocess.run(["git", "clone", "-q", "--depth", "1", url, src], check=True)
        text, info = read_project(src)
        lib_text, dropped = loadable_library(text)
        for name, meta in sorted(info.items()):
            body = next((c for c in text if re.search(rf"(?i)\b{meta['kind']}\s+{name}\b", c)), None)
            if not body or not TIMING.search(body) or meta["kind"] == "FUNCTION":
                continue
            if "TEST" in name:
                continue
            status = "ok"
            try:
                prog = parse_program(lib_text, name)
                it = Interp(prog)
                st = it.init_state()
                inp = {d.name: (v, None) for d, v in zip(it.inputs, it.default_inputs().values())}
                inp = {k: (v, None) for k, v in it.default_inputs().items()}
                for _ in range(200):
                    it.cycle(st, dict(inp), [])
                if not prog.branch_lines:
                    status = "no-branches"
            except Exception as e:
                status = f"unsupported: {type(e).__name__}: {str(e)[:60]}"
            report.append((proj, name, status, len(it.inputs) if status == "ok" else 0))
            if status == "ok":
                uut, harness = name, ""
                tins = [d for d in prog.inputs() if d.type == "TIME"]
                if prog.kind == "FUNCTION_BLOCK" and tins:
                    # configured view: TIME parameters fixed to their declared defaults
                    uut = "APP_" + name
                    others = [d for d in prog.inputs() if d.type != "TIME"]
                    args = [f"{d.name} := T#{(it.default_inputs()[d.name] or 5000)}ms" for d in tins]
                    args += [f"{d.name} := {d.name}" for d in others]
                    lines = [f"PROGRAM {uut}", "VAR_INPUT"] + [f"    {d.name} : {d.type};" for d in others]
                    lines += ["END_VAR", "VAR_OUTPUT"] + [f"    O_{d.name} : {d.type};" for d in prog.outputs()]
                    lines += ["END_VAR", "VAR", f"    UUT : {name};", "END_VAR", f"UUT({', '.join(args)});"]
                    lines += [f"O_{d.name} := UUT.{d.name};" for d in prog.outputs()] + ["END_PROGRAM", ""]
                    harness = "\n".join(lines)
                with open(os.path.join(OUT, f"{proj}__{name}.st"), "w") as f:
                    f.write(f"(* imported from {url} ({lic}): {meta['file']} *)\n" + lib_text +
                            "\n" + harness + f"\n(* UUT {uut} *)\n")
    for r in report:
        print(f"{r[0]:14s} {r[1]:28s} {r[2]}  inputs={r[3]}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("project", nargs="?")
    ap.add_argument("--out")
    ap.add_argument("--fetch", action="store_true")
    a = ap.parse_args()
    if a.fetch:
        fetch()
        return
    text, info = read_project(a.project)
    lib_text, dropped = loadable_library(text)
    if dropped:
        print("not loadable:", dropped)
    out = a.out or os.path.join(OUT, os.path.basename(os.path.abspath(a.project)) + ".st")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    open(out, "w").write(lib_text)
    print(f"wrote {out}: {len(info)} POUs")


if __name__ == "__main__":
    main()
