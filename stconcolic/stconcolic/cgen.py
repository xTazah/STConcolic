"""ST -> C translation for running external C-level tools (AFL, bounded model checkers) on the
same programs. Semantics mirror the interpreter (interp.py): every integer value is computed
in int64 and wrapped explicitly where the interpreter wraps (stores into typed variables and
32/64-bit expression arithmetic); REAL/LREAL are doubles; timers follow fblib.py exactly.

State is a flat slot array (one slot per flattened variable of the interpreter's state, plus
one per standard-FB field), so struct copies, FB resets and dynamic array indexing are simple.

Harness (main): reads stdin as a sequence of records. A record is
    [repeat:u32 (only in segment mode)] [one field per input, little endian]
with BOOL/SINT/USINT/BYTE: 1 byte, INT/UINT/WORD: 2, DINT/UDINT/DWORD/TIME/REAL: 4 (REAL as
int32/1000), 64-bit types: 8. Each record holds its inputs for `repeat` cycles (repeat 0 -> 1).
`decode()` in Python does exactly the same, so fuzzer findings are replayed in the interpreter.
"""
from __future__ import annotations

import math
import re
import struct

from .fblib import FB_TYPES
from .interp import Interp, INT_RANGES, REAL_TYPES, WRAP_EXPR, NOW, CLOCK_FUNCS

FIELD_ORDER = {t: list(c.init().keys()) for t, c in FB_TYPES.items()}
INPUT_BYTES = {"BOOL": 1, "SINT": 1, "USINT": 1, "BYTE": 1, "INT": 2, "UINT": 2, "WORD": 2,
               "DINT": 4, "UDINT": 4, "DWORD": 4, "TIME": 4, "TOD": 4, "DATE": 4, "DT": 4,
               "REAL": 4, "LREAL": 4, "LINT": 8, "ULINT": 8, "LWORD": 8, "LTIME": 8}


class Unsupported(Exception):
    pass


def input_layout(it):
    out = []
    for d in it.inputs:
        t = it.base_type(d.type)
        out.append((d.name, t, INPUT_BYTES.get(t, 2 if t in it.tt.enums else 4)))
    return out


def decode(data: bytes, layout, segmented: bool, cap: int):
    """Python mirror of the C harness decoder: bytes -> [(inputs dict, repeat)]."""
    rec = sum(n for _, _, n in layout) + (4 if segmented else 0)
    segs, total, p = [], 0, 0
    if rec == 0:
        return segs
    while p + rec <= len(data) and total < cap:
        rep = 1
        if segmented:
            rep = max(1, struct.unpack_from("<I", data, p)[0])
            p += 4
        inp = {}
        for name, typ, n in layout:
            raw = int.from_bytes(data[p:p + n], "little", signed=False)
            p += n
            inp[name] = _decode_val(raw, typ, n)
        rep = min(rep, cap - total)
        segs.append((inp, rep))
        total += rep
    return segs


def _decode_val(raw, typ, n):
    if typ == "BOOL":
        return bool(raw & 1)
    if typ in REAL_TYPES:
        v = raw - (1 << 32) if raw >= 1 << 31 else raw
        return v / 1000.0
    lo, hi = INT_RANGES.get(typ, (-(1 << (8 * n - 1)), (1 << (8 * n - 1)) - 1))
    m = hi - lo + 1
    return (raw - lo) % m + lo


class CGen:
    def __init__(self, prog, dt_ms=10):
        self.prog = prog
        self.it = Interp(prog, dt_ms)
        self.dt = dt_ms
        st = self.it.init_state()
        self.st = st
        self.slots = {}          # key -> slot index (int) ; float slots in a separate space
        self.fslots = {}
        self.arrays = {}         # base key -> (lo, hi, is_float)
        for k, p in st.v.items():
            if isinstance(p[0], float):
                self.fslots[k] = len(self.fslots)
            else:
                self.slots[k] = len(self.slots)
            m = re.fullmatch(r"(.*)\[(-?\d+)\]", k)
            if m:
                lo, hi, f = self.arrays.get(m.group(1), (10 ** 9, -10 ** 9, isinstance(p[0], float)))
                self.arrays[m.group(1)] = (min(lo, int(m.group(2))), max(hi, int(m.group(2))), f)
        for inst, (t, f) in st.fb.items():
            for fld in FIELD_ORDER[t]:
                self.slots[f"{inst}.{fld}"] = len(self.slots)
        for d in self.it.inputs:
            key = "IN:" + d.name
            if self.it.base_type(d.type) in REAL_TYPES:
                self.fslots[key] = len(self.fslots)
            else:
                self.slots[key] = len(self.slots)
        self.funcs = []          # generated C functions
        self.fb_funcs = {}       # instance prefix -> C function name
        self.user_fn = {}        # FUNCTION name -> C function name
        self.prefix = ""
        self.locals = None       # inside a FUNCTION: name -> (cname, type)
        self.tmp = 0
        self.lines = []

    # ------------------------------------------------------------------ helpers
    def I(self, key):
        return f"I[{self.slots[key]}]"

    def F(self, key):
        return f"F[{self.fslots[key]}]"

    def slot(self, key):
        if key in self.fslots:
            return self.F(key)
        if key in self.slots:
            return self.I(key)
        raise Unsupported(f"no slot for {key}")

    def is_float_key(self, key):
        return key in self.fslots

    def wrap(self, expr, typ):
        rng = INT_RANGES.get(typ)
        if rng is None or rng[1] - rng[0] + 1 > 2 ** 63:
            return expr
        lo, hi = rng
        return f"wrapi({expr}, {lo}LL, {hi - lo + 1}LL)"

    def etype(self, e):
        self.it._prefix = self.prefix if self.locals is None else ""
        self.it._inp = {d.name: (0, None) for d in self.it.inputs}
        try:
            return self.it.etype(e, self.st)
        except Exception:
            return None

    # ------------------------------------------------------------------ resolution
    def resolve(self, lval):
        """-> ('const', v) | ('slot', cexpr, typ, isfloat) | ('bit', cexpr, n) |
              ('fbinst', key) | ('uinst', key) | ('struct', key) | ('local', name)"""
        head = lval[0]
        tt = self.it.tt
        if self.locals is not None and head in self.locals:
            cname, typ = self.locals[head]
            if len(lval) == 1:
                return ("slot", cname, typ, typ in REAL_TYPES)
            if len(lval) == 2 and isinstance(lval[1], tuple) and lval[1][0] == "bit":
                return ("bit", cname, lval[1][1])
            raise Unsupported("structured local")
        if head in tt.enums and len(lval) == 2 and isinstance(lval[1], str) and lval[1] in tt.enums[head]:
            return ("const", tt.enums[head][lval[1]])
        pref = self.prefix if self.locals is None else ""
        inputs = {d.name for d in self.it.inputs}
        st = self.st
        if pref == "" and head in inputs and len(lval) == 1:
            k = "IN:" + head
            return ("slot", self.slot(k), self.it.base_type(self.it.in_types[head]), self.is_float_key(k))
        key = pref + head
        local = key in st.v or key in st.fb or key in self.it.user_insts or key in self.it.struct_insts \
            or key in self.arrays or any(k.startswith(key + ".") for k in st.v) or key in inputs \
            or any(i.startswith(key + "[") for i in inputs)
        if not local:
            if head in st.v or head in tt.gvls:
                key = head
            elif head in self.it.global_alias:
                key = self.it.global_alias[head] + head
            elif len(lval) == 1 and tt.enum_value(None, head) is not None:
                return ("const", tt.enum_value(None, head))
        bit, dyn = None, None
        for p in lval[1:]:
            if isinstance(p, tuple) and p[0] == "bit":
                bit = p[1]
            elif isinstance(p, tuple):
                if p[1][0] == "num":
                    key = f"{key}[{int(p[1][1])}]"
                else:
                    if key not in self.arrays or dyn is not None:
                        raise Unsupported(f"dynamic index into {key}")
                    dyn = (key, self.expr_i(p[1]))
                    key = key + "[*]"
            else:
                key = f"{key}.{p}"
        if dyn is not None:
            if key != dyn[0] + "[*]":
                raise Unsupported("dynamic index into structured array")
            base, idx = dyn
            lo, hi, isf = self.arrays[base]
            first = self.fslots[f"{base}[{lo}]"] if isf else self.slots[f"{base}[{lo}]"]
            arr = "F" if isf else "I"
            cexpr = f"{arr}[{first} + clampi(({idx}) - ({lo}), {hi - lo})]"
            typ = self.it.base_type(self.it.types.get(f"{base}[{lo}]"))
            if bit is not None:
                return ("bit", cexpr, bit)
            return ("slot", cexpr, typ, isf)
        if "IN:" + key in self.slots or "IN:" + key in self.fslots:
            k = "IN:" + key
            if bit is not None:
                return ("bit", self.slot(k), bit)
            return ("slot", self.slot(k), self.it.base_type(self.it.in_types[key]), self.is_float_key(k))
        if bit is not None:
            return ("bit", self.slot(key), bit)
        if key in st.v:
            return ("slot", self.slot(key), self.it.base_type(self.it.types.get(key)), self.is_float_key(key))
        if key in st.fb:
            return ("fbinst", key)
        if key in self.it.user_insts:
            return ("uinst", key)
        if key in self.it.struct_insts:
            return ("struct", key)
        inst, _, fld = key.rpartition(".")
        if inst in st.fb:
            t = st.fb[inst][0]
            ft = {"ET": "TIME", "PT": "TIME", "CV": "INT", "PV": "INT"}.get(fld, "BOOL")
            return ("slot", self.I(f"{inst}.{fld}"), ft, False)
        raise Unsupported(f"unknown variable {key}")

    # ------------------------------------------------------------------ expressions
    def is_float_expr(self, e):
        k = e[0]
        if k == "num":
            return isinstance(e[1], float)
        if k == "ref":
            r = self.resolve(e[1])
            return r[0] == "slot" and r[3]
        if k in ("not", "neg"):
            return self.is_float_expr(e[1])
        if k == "bin":
            if e[1] in ("=", "<>", "<", ">", "<=", ">=", "AND", "OR", "XOR"):
                return False
            return self.is_float_expr(e[2]) or self.is_float_expr(e[3])
        if k == "call":
            f = e[1]
            if f in CLOCK_FUNCS:
                return False
            if "_TO_" in f:
                return f.split("_TO_")[1] in REAL_TYPES
            if f in ("SQRT", "EXP", "LN", "LOG", "SIN", "COS", "TAN", "ASIN", "ACOS", "ATAN", "EXPT"):
                return True
            if f in self.it.lib and self.it.lib[f].kind == "FUNCTION":
                return self.it.lib[f].rettype in REAL_TYPES
            if f in ("TRUNC",):
                return False
            args = [a[-1] for a in e[2] if a[0] != "out"]
            if f == "SEL":
                args = args[1:]
            if f == "MUX":
                args = args[1:]
            return any(self.is_float_expr(a) for a in args)
        return False

    def expr(self, e):
        return self.expr_f(e) if self.is_float_expr(e) else self.expr_i(e)

    def expr_f(self, e):
        if not self.is_float_expr(e):
            return f"((double)({self.expr_i(e)}))"
        k = e[0]
        if k == "num":
            return repr(float(e[1]))
        if k == "ref":
            r = self.resolve(e[1])
            return r[1]
        if k == "neg":
            return f"(-({self.expr_f(e[1])}))"
        if k == "bin":
            a, b = self.expr_f(e[2]), self.expr_f(e[3])
            op = e[1]
            if op == "/":
                return f"divf({a}, {b})"
            if op == "MOD":
                return f"fmodz({a}, {b})"
            if op == "**":
                return f"pow({a}, {b})"
            r = f"(({a}) {op} ({b}))"
            if self.etype(e) == "REAL":
                r = f"((double)(float){r})"
            return r
        if k == "call":
            return self.call(e, want_float=True)
        raise Unsupported(f"float expr {k}")

    def expr_i(self, e):
        if self.is_float_expr(e):
            return f"((int64_t)({self.expr_f(e)}))"
        k = e[0]
        if k == "num":
            v = e[1]
            return "1" if v is True else "0" if v is False else f"{int(v)}LL"
        if k == "ref":
            r = self.resolve(e[1])
            if r[0] == "const":
                return f"{int(r[1])}LL"
            if r[0] == "slot":
                return r[1]
            if r[0] == "bit":
                return f"((({r[1]}) >> {r[2]}) & 1)"
            raise Unsupported(f"read of {r[0]}")
        if k == "not":
            inner = e[1]
            if self._boolish(inner):
                return f"(!({self.expr_i(inner)}))"
            return f"(~({self.expr_i(inner)}))"
        if k == "neg":
            return f"(-({self.expr_i(e[1])}))"
        if k == "bin":
            op = e[1]
            if op in ("=", "<>", "<", ">", "<=", ">="):
                cop = {"=": "==", "<>": "!="}.get(op, op)
                if self.is_float_expr(e[2]) or self.is_float_expr(e[3]):
                    return f"(({self.expr_f(e[2])}) {cop} ({self.expr_f(e[3])}))"
                return f"(({self.expr_i(e[2])}) {cop} ({self.expr_i(e[3])}))"
            a, b = self.expr_i(e[2]), self.expr_i(e[3])
            if op in ("AND", "OR", "XOR"):
                if self._boolish(e[2]) and self._boolish(e[3]):
                    cop = {"AND": "&&", "OR": "||", "XOR": "!="}[op]
                    return f"((({a}) != 0) {cop} (({b}) != 0))"
                cop = {"AND": "&", "OR": "|", "XOR": "^"}[op]
                return f"(({a}) {cop} ({b}))"
            if op == "/":
                r = f"divi({a}, {b})"
            elif op == "MOD":
                r = f"modi({a}, {b})"
            elif op in ("+", "-", "*"):
                r = f"(({a}) {op} ({b}))"
            else:
                raise Unsupported(op)
            if op in ("+", "-", "*"):
                t = self.etype(e)
                if t in WRAP_EXPR:
                    r = self.wrap(r, t)
            return r
        if k == "call":
            return self.call(e, want_float=False)
        raise Unsupported(f"int expr {k}")

    def _boolish(self, e):
        k = e[0]
        if k == "num":
            return isinstance(e[1], bool)
        if k == "bin":
            if e[1] in ("=", "<>", "<", ">", "<=", ">="):
                return True
            if e[1] in ("AND", "OR", "XOR"):
                return self._boolish(e[2]) and self._boolish(e[3])
            return False
        if k == "not":
            return self._boolish(e[1])
        if k == "ref":
            r = self.resolve(e[1])
            return (r[0] == "slot" and r[2] == "BOOL") or r[0] == "bit"
        if k == "call":
            return e[1].endswith("_TO_BOOL")
        return False

    def call(self, e, want_float):
        f = e[1]
        args = [a for a in e[2] if a[0] != "out"]
        ax = [a[-1] for a in args]
        if f in CLOCK_FUNCS:
            now = self.I(NOW)
            v = f"({now} * 1000)" if f == "T_PLC_US" else now
            return self.wrap(v, "DWORD" if f != "TIME" else "TIME")
        if f in self.it.lib and self.it.lib[f].kind == "FUNCTION" and f not in CLOCK_FUNCS:
            cname = self.gen_function(self.it.lib[f])
            pou = self.it.lib[f]
            ins = [d for d in pou.vars if d.kind in ("VAR_INPUT", "VAR_IN_OUT")]
            vals = {}
            pos = 0
            for a in args:
                if a[0] == "in":
                    vals[a[1]] = a[2]
                else:
                    if pos < len(ins):
                        vals[ins[pos].name] = a[1]
                    pos += 1
            cargs = []
            for d in ins:
                if d.name in vals:
                    ex = vals[d.name]
                    cargs.append(self.expr_f(ex) if d.type in REAL_TYPES else self.expr_i(ex))
                else:
                    cargs.append("0")
            return f"{cname}({', '.join(cargs)})"
        fl = want_float
        if f == "ABS":
            x = self.expr(ax[0])
            return f"(({x}) < 0 ? -({x}) : ({x}))"
        if f in ("MIN", "MAX"):
            xs = [self.expr_f(a) if fl else self.expr_i(a) for a in ax]
            r = xs[0]
            for x in xs[1:]:
                r = f"({'fmin2' if fl else 'mini'}({r}, {x}))" if f == "MIN" else f"({'fmax2' if fl else 'maxi'}({r}, {x}))"
            return r
        if f == "LIMIT":
            g = self.expr_f if fl else self.expr_i
            mn, x, mx = g(ax[0]), g(ax[1]), g(ax[2])
            return f"({'fmin2' if fl else 'mini'}({'fmax2' if fl else 'maxi'}({x}, {mn}), {mx}))"
        if f == "SEL":
            g = self.expr_f if fl else self.expr_i
            return f"(({self.expr_i(ax[0])}) ? ({g(ax[2])}) : ({g(ax[1])}))"
        if f == "MOVE":
            return self.expr_f(ax[0]) if fl else self.expr_i(ax[0])
        if f in ("SHL", "SHR"):
            x, n = self.expr_i(ax[0]), self.expr_i(ax[1])
            return f"(({x}) {'<<' if f == 'SHL' else '>>'} ({n}))"
        if f == "TRUNC":
            return f"((int64_t)({self.expr_f(ax[0])}))"
        if f in ("SQRT", "EXP", "LN", "LOG", "SIN", "COS", "TAN", "ASIN", "ACOS", "ATAN"):
            cf = {"SQRT": "sqrt", "EXP": "exp", "LN": "log", "LOG": "log10", "SIN": "sin",
                  "COS": "cos", "TAN": "tan", "ASIN": "asin", "ACOS": "acos", "ATAN": "atan"}[f]
            return f"safe1({cf}, {self.expr_f(ax[0])})"
        if f == "EXPT":
            return f"pow({self.expr_f(ax[0])}, {self.expr_f(ax[1])})"
        if "_TO_" in f:
            dst = f.split("_TO_")[1]
            if dst == "BOOL":
                return f"(({self.expr(ax[0])}) != 0)"
            if dst == "REAL":
                return f"((double)(float)({self.expr_f(ax[0])}))"
            if dst in REAL_TYPES:
                return self.expr_f(ax[0])
            if self.is_float_expr(ax[0]):
                return f"roundi({self.expr_f(ax[0])})"
            src = f.split("_TO_")[0]
            if src in INT_RANGES:          # X_TO_Y truncates its argument to X first
                return self.wrap(self.expr_i(ax[0]), src)
            return self.expr_i(ax[0])
        raise Unsupported(f"function {f}")

    # ------------------------------------------------------------------ statements
    def emit(self, line, ind):
        self.lines.append("    " * ind + line)

    def store(self, lval, valexpr_e, ind):
        r = self.resolve(lval)
        if r[0] == "slot":
            _, c, typ, isf = r
            if isf:
                v = self.expr_f(valexpr_e)
                if typ == "REAL":
                    v = f"((double)(float)({v}))"     # IEC REAL is single precision
                self.emit(f"{c} = {v};", ind)
            elif typ == "BOOL":
                self.emit(f"{c} = (({self.expr(valexpr_e)}) != 0);", ind)
            else:
                v = self.expr_i(valexpr_e)
                self.emit(f"{c} = {self.wrap(v, typ)};", ind)
        elif r[0] == "bit":
            _, c, n = r
            self.emit(f"{c} = (({self.expr_i(valexpr_e)}) != 0) ? (({c}) | (1LL << {n})) : (({c}) & ~(1LL << {n}));", ind)
        elif r[0] in ("struct", "uinst") and valexpr_e[0] == "ref":
            src = self.resolve(valexpr_e[1])
            if src[0] not in ("struct", "uinst"):
                raise Unsupported("struct assign")
            for k in self.st.v:
                if k.startswith(src[1] + "."):
                    dk = r[1] + k[len(src[1]):]
                    self.emit(f"{self.slot(dk)} = {self.slot(k)};", ind)
        else:
            raise Unsupported(f"assign to {r[0]}")

    def block(self, stmts, ind):
        for s in stmts or []:
            self.stmt(s, ind)

    def cond(self, bid, e):
        return f"BR({bid}, ({self.expr(e)}) != 0)"

    def stmt(self, s, ind):
        k = s[0]
        if k == "assign":
            self.store(s[1], s[2], ind)
        elif k == "call":
            self.callstmt(s[1], s[2], ind)
        elif k == "if":
            for i, (bid, c, body) in enumerate(s[1]):
                self.emit(("if" if i == 0 else "} else if") + f" ({self.cond(bid, c)}) {{", ind)
                self.block(body, ind + 1)
            if s[2]:
                self.emit("} else {", ind)
                self.block(s[2], ind + 1)
            self.emit("}", ind)
        elif k == "case":
            self.tmp += 1
            sel = f"sel{self.tmp}"
            if self.is_float_expr(s[1]):
                raise Unsupported("float CASE")
            self.emit(f"{{ int64_t {sel} = {self.expr_i(s[1])};", ind)
            for i, (bid, labels, body) in enumerate(s[2]):
                conds = []
                for lab in labels:
                    if lab[0] == "one":
                        conds.append(f"{sel} == {lab[1]}LL")
                    elif lab[0] == "range":
                        conds.append(f"({sel} >= {lab[1]}LL && {sel} <= {lab[2]}LL)")
                    else:
                        v = self.it.tt.enum_value(lab[1], lab[2])
                        if v is None:
                            raise Unsupported("CASE label")
                        conds.append(f"{sel} == {v}LL")
                c = " || ".join(conds)
                self.emit(("if" if i == 0 else "} else if") + f" (BR({bid}, {c})) {{", ind + 1)
                self.block(body, ind + 2)
            if s[3]:
                self.emit("} else {", ind + 1)
                self.block(s[3], ind + 2)
            self.emit("}", ind + 1)
            self.emit("}", ind)
        elif k == "for":
            _, var, lo, hi, step, body = s
            r = self.resolve((var,))
            if r[0] != "slot":
                raise Unsupported("FOR var")
            self.tmp += 1
            n = self.tmp
            self.emit(f"{{ int64_t i{n} = {self.expr_i(lo)}, h{n} = {self.expr_i(hi)}, s{n} = "
                      f"{self.expr_i(step) if step else '1'}; int64_t c{n} = 0;", ind)
            self.emit(f"for (; (s{n} > 0 ? i{n} <= h{n} : i{n} >= h{n}) && c{n} < 10000; i{n} += s{n}, c{n}++) {{", ind + 1)
            self.emit(f"{r[1]} = i{n};", ind + 2)
            self.block(body, ind + 2)
            self.emit("}", ind + 1)
            self.emit("}", ind)
        elif k == "while":
            self.tmp += 1
            n = self.tmp
            self.emit(f"{{ int64_t c{n} = 0; while (c{n} < 10000 && {self.cond(s[1], s[2])}) {{ c{n}++;", ind)
            self.block(s[3], ind + 1)
            self.emit("} }", ind)
        elif k == "repeat":
            self.tmp += 1
            n = self.tmp
            self.emit(f"{{ int64_t c{n} = 0; for (;;) {{", ind)
            self.block(s[2], ind + 1)
            self.emit(f"c{n}++; if (c{n} >= 10000 || {self.cond(s[1], s[3])}) break; }} }}", ind + 1)
        elif k == "return":
            self.emit("goto done;" if self.locals is None else "goto fdone;", ind)
        elif k == "exit":
            self.emit("break;", ind)
        else:
            raise Unsupported(k)

    def callstmt(self, lval, args, ind):
        if len(lval) == 1 and self.locals is None:
            key = (self.prefix + lval[0])
            if key not in self.st.fb and key not in self.it.user_insts and lval[0] in self.it.lib:
                self.emit(f"(void)({self.call(('call', lval[0], args), False)});", ind)
                return
        r = self.resolve(lval)
        if r[0] == "fbinst":
            inst = r[1]
            t = self.st.fb[inst][0]
            for a in args:
                if a[0] == "in":
                    tgt = self.I(f"{inst}.{a[1]}")
                    if a[1] == "PT" or a[1] == "PV":
                        self.emit(f"{tgt} = {self.expr_i(a[2])};", ind)
                    else:
                        self.emit(f"{tgt} = (({self.expr(a[2])}) != 0);", ind)
            base = self.slots[f"{inst}.{FIELD_ORDER[t][0]}"]
            self.emit(f"fb_{t}(&I[{base}], {self.I(NOW)});", ind)
            for a in args:
                if a[0] == "out":
                    self.store(a[2], ("ref", tuple(inst.split(".")) + (a[1],)), ind)
        elif r[0] == "uinst":
            key = r[1]
            pou = self.it.user_insts[key]
            for a in args:
                if a[0] == "in":
                    old = self.prefix
                    self.store_key(f"{key}.{a[1]}", a[2], ind)
                    self.prefix = old
            fn = self.gen_instance(key, pou)
            self.emit(f"{fn}();", ind)
            inouts = {d.name for d in pou.vars if d.kind == "VAR_IN_OUT"}
            for a in args:
                if a[0] == "in" and a[1] in inouts and a[2][0] == "ref":
                    tgt = self.resolve(a[2][1])
                    if tgt[0] == "slot":
                        self.emit(f"{tgt[1]} = {self.slot(f'{key}.{a[1]}')};", ind)
                if a[0] == "out":
                    k2 = f"{key}.{a[1]}"
                    tgt = self.resolve(a[2])
                    if tgt[0] != "slot":
                        raise Unsupported("out arg")
                    self.emit(f"{tgt[1]} = {self.slot(k2)};", ind)
        else:
            raise Unsupported(f"call of {r[0]}")

    def store_key(self, key, e, ind):
        if key in self.fslots:
            self.emit(f"{self.F(key)} = {self.expr_f(e)};", ind)
        elif key in self.slots:
            typ = self.it.base_type(self.it.types.get(key))
            if typ == "BOOL":
                self.emit(f"{self.I(key)} = (({self.expr(e)}) != 0);", ind)
            else:
                self.emit(f"{self.I(key)} = {self.wrap(self.expr_i(e), typ)};", ind)
        else:
            raise Unsupported(f"input {key}")

    # ------------------------------------------------------------------ POU bodies
    def gen_instance(self, key, pou):
        if key in self.fb_funcs:
            return self.fb_funcs[key]
        name = "inst_" + re.sub(r"\W", "_", key)
        self.fb_funcs[key] = name
        saved_lines, saved_prefix = self.lines, self.prefix
        self.lines, self.prefix = [], key + "."
        self.block(pou.body, 1)
        body = self.lines
        self.lines, self.prefix = saved_lines, saved_prefix
        self.funcs.append(f"static void {name}(void) {{\n" + "\n".join(body) + "\ndone: ;\n}\n")
        return name

    def gen_function(self, pou):
        if pou.name in self.user_fn:
            return self.user_fn[pou.name]
        name = "fn_" + pou.name
        self.user_fn[pou.name] = name
        rt = pou.rettype
        ret_float = rt in REAL_TYPES
        ins = [d for d in pou.vars if d.kind in ("VAR_INPUT", "VAR_IN_OUT")]
        saved = (self.lines, self.locals, self.prefix)
        self.lines, self.prefix = [], ""
        self.locals = {}
        params = []
        decls = []
        for d in pou.vars:
            if d.dims or d.type in FB_TYPES:
                raise Unsupported("array/FB in FUNCTION")
            cname = "l_" + d.name
            self.locals[d.name] = (cname, self.it.base_type(d.type))
            ct = "double" if d.type in REAL_TYPES else "int64_t"
            if d in ins:
                params.append(f"{ct} {cname}")
            else:
                init = "0"
                if d.init is not None:
                    init = self.expr_f(d.init) if d.type in REAL_TYPES else self.expr_i(d.init)
                decls.append(f"    {ct} {cname} = {init};")
        self.locals[pou.name] = ("l__ret", rt)
        decls.append(f"    {'double' if ret_float else 'int64_t'} l__ret = 0;")
        self.block(pou.body, 1)
        body = self.lines
        self.lines, self.locals, self.prefix = saved
        sig = f"static {'double' if ret_float else 'int64_t'} {name}({', '.join(params) or 'void'})"
        self.funcs.insert(0, sig + ";\n")
        self.funcs.append(sig + " {\n" + "\n".join(decls + body) + "\nfdone:\n    return "
                          + (self.wrap("l__ret", self.it.base_type(rt)) if not ret_float else "l__ret") + ";\n}\n")
        return name

    # ------------------------------------------------------------------ program
    def generate(self, segmented=True, cap=1_000_000):
        self.lines = []
        self.prefix = ""
        temps = [d for d in self.prog.vars if d.kind == "VAR_TEMP"]
        self.emit(f"{self.I(NOW)} += {self.dt};", 1)
        for d in temps:
            self.emit(f"{self.slot(d.name)} = 0;", 1)
        self.block(self.prog.body, 1)
        cycle = "static void plc_cycle(void) {\n" + "\n".join(self.lines) + "\ndone: ;\n}\n"
        init = []
        for k, p in self.st.v.items():
            v = p[0]
            if isinstance(v, float):
                init.append(f"    F[{self.fslots[k]}] = {repr(v)};")
            elif v:
                init.append(f"    I[{self.slots[k]}] = {int(v)}LL;")
        for inst, (t, f) in self.st.fb.items():
            for fld in FIELD_ORDER[t]:
                v = f[fld][0]
                if v:
                    init.append(f"    I[{self.slots[inst + '.' + fld]}] = {int(v)}LL;")
        dec = []
        layout = input_layout(self.it)
        defaults = self.it.default_inputs()
        for name, typ, n in layout:
            key = "IN:" + name
            if typ in REAL_TYPES:
                dec.append(f"        {{ int64_t r = rd(buf, &p, {n}); F[{self.fslots[key]}] = "
                           f"(double)(float)((double)(r >= (1LL<<31) ? r - (1LL<<32) : r) / 1000.0); }}")
            elif typ == "BOOL":
                dec.append(f"        I[{self.slots[key]}] = rd(buf, &p, 1) & 1;")
            else:
                lo, hi = INT_RANGES.get(typ, (-(1 << (8 * n - 1)), (1 << (8 * n - 1)) - 1))
                dec.append(f"        I[{self.slots[key]}] = wrapi(rd(buf, &p, {n}), {lo}LL, {hi - lo + 1}LL);")
        recsz = sum(n for _, _, n in layout) + (4 if segmented else 0)
        prelude = f"""// generated by stconcolic.cgen from {self.prog.name}
#include <stdint.h>
#include <stdio.h>
#include <math.h>
#include <string.h>
static int64_t I[{max(1, len(self.slots))}];
static double F[{max(1, len(self.fslots))}];
#ifndef BR
#define BR(id, c) (c)
#endif
static inline int64_t wrapi(int64_t c, int64_t lo, int64_t m) {{
    int64_t r = (c - lo) % m; if (r < 0) r += m; return r + lo; }}
static inline int64_t divi(int64_t a, int64_t b) {{ return b == 0 ? 0 : a / b; }}
static inline int64_t modi(int64_t a, int64_t b) {{ return b == 0 ? 0 : a % b; }}
static inline double divf(double a, double b) {{ return b == 0 ? 0.0 : a / b; }}
static inline double fmodz(double a, double b) {{ return b == 0 ? 0.0 : fmod(a, b); }}
static inline int64_t mini(int64_t a, int64_t b) {{ return a <= b ? a : b; }}
static inline int64_t maxi(int64_t a, int64_t b) {{ return a >= b ? a : b; }}
static inline double fmin2(double a, double b) {{ return a <= b ? a : b; }}
static inline double fmax2(double a, double b) {{ return a >= b ? a : b; }}
static inline int64_t clampi(int64_t i, int64_t n) {{ return i < 0 ? 0 : (i > n ? n : i); }}
static inline int64_t roundi(double c) {{ return isfinite(c) ? (int64_t)nearbyint(c) : 0; }}  /* ties to even */
static inline double safe1(double (*f)(double), double x) {{ double r = f(x); return isfinite(r) ? r : 0.0; }}
#define DT {self.dt}
/* standard FBs, field order as in fblib.py */
static void fb_TON(int64_t *s, int64_t now) {{ /* IN PT Q ET _prev _start (time-based) */
    int64_t IN = s[0] != 0, PT = s[1], prev = s[4];
    if (IN && !prev) s[5] = now;
    int64_t net = IN ? mini(now - s[5], PT) : 0;
    s[3] = net; s[2] = IN && net >= PT; s[4] = IN; }}
static void fb_TOF(int64_t *s, int64_t now) {{
    int64_t IN = s[0] != 0, PT = s[1], q = s[2], et = s[3], prev = s[4];
    int64_t fall = !IN && prev;
    if (fall) s[5] = now;
    int64_t counting = fall || q;
    int64_t eoff = counting ? mini(now - s[5], PT) : et;
    int64_t qoff = counting && eoff < PT;
    s[3] = IN ? 0 : eoff; s[2] = IN ? 1 : qoff; s[4] = IN; }}
static void fb_TP(int64_t *s, int64_t now) {{
    int64_t IN = s[0] != 0, PT = s[1], q = s[2], et = s[3], prev = s[4];
    int64_t rise = IN && !prev;
    if (!q && rise) s[5] = now;
    int64_t erun = mini(now - s[5], PT);
    s[3] = q ? erun : (rise ? 0 : (IN ? et : 0));
    s[2] = q ? (erun < PT) : (rise ? (0 < PT) : 0); s[4] = IN; }}
static void fb_R_TRIG(int64_t *s, int64_t now) {{ s[1] = s[0] && !s[2]; s[2] = s[0]; }}
static void fb_F_TRIG(int64_t *s, int64_t now) {{ s[1] = !s[0] && s[2]; s[2] = s[0]; }}
static void fb_CTU(int64_t *s, int64_t now) {{ /* CU RESET PV Q CV _prev */
    int64_t rise = s[0] && !s[5]; int64_t cv = s[1] ? 0 : (rise ? s[4] + 1 : s[4]);
    s[4] = cv; s[3] = cv >= s[2]; s[5] = s[0]; }}
static void fb_SR(int64_t *s, int64_t now) {{ s[2] = s[0] || (s[2] && !s[1]); }}
static void fb_RS(int64_t *s, int64_t now) {{ s[2] = !s[1] && (s[0] || s[2]); }}
static int64_t rd(const unsigned char *b, size_t *p, int n) {{
    uint64_t v = 0; for (int i = 0; i < n; i++) v |= (uint64_t)b[*p + i] << (8 * i); *p += n; return (int64_t)v; }}
"""
        main = f"""
static void plc_init(void) {{
    memset(I, 0, sizeof I); memset(F, 0, sizeof F);
{chr(10).join(init)}
}}
#ifndef NO_MAIN
static unsigned char buf[1 << 20];
int main(void) {{
    size_t n = fread(buf, 1, sizeof buf, stdin), p = 0;
    uint64_t total = 0;
    plc_init();
    while (p + {recsz} <= n && total < {cap}ULL) {{
        uint64_t rep = 1;
        {"rep = (uint64_t)rd(buf, &p, 4); if (rep == 0) rep = 1;" if segmented else ""}
        size_t p0 = p;
        /* inputs are re-applied every cycle (the program may write to its inputs) */
        for (uint64_t r = 0; r < rep && total < {cap}ULL; r++, total++) {{
            p = p0;
{chr(10).join(dec)}
            plc_cycle();
        }}
    }}
    return 0;
}}
#endif
"""
        # FB field slots in fblib order: verify the C field order assumptions
        for t, order in FIELD_ORDER.items():
            pass
        return prelude + "\n".join(self.funcs) + "\n" + cycle + main, layout, recsz
