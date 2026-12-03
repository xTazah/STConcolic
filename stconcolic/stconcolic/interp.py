"""Concolic interpreter for one PLC scan cycle of an ST POU (PROGRAM or FUNCTION_BLOCK).

State layout (flat): every scalar of the unit under test and of nested *user* FB instances
lives in State.v under a dotted key ("X.Y.START", "A[3]"); standard FB instances (TON, ...)
live in State.fb under their dotted key. "__NOW" is the PLC clock in ms (advanced by dt at
the start of every cycle; read by TIME(), T_PLC_MS(), T_PLC_US()).
"""
from __future__ import annotations

import math
import struct

import z3

from . import cval
from .cval import C, ITE
from .fblib import FB_TYPES, TIMER_TYPES
from .parser import TypeTable, VarDecl

INT_RANGES = {
    "SINT": (-128, 127), "USINT": (0, 255), "BYTE": (0, 255),
    "INT": (-32768, 32767), "UINT": (0, 65535), "WORD": (0, 65535),
    "DINT": (-2**31, 2**31 - 1), "UDINT": (0, 2**32 - 1), "DWORD": (0, 2**32 - 1),
    "LINT": (-2**63, 2**63 - 1), "ULINT": (0, 2**64 - 1), "LWORD": (0, 2**64 - 1),
    "TIME": (0, 2**32 - 1), "LTIME": (0, 2**64 - 1), "TOD": (0, 86_400_000 - 1),
    "DT": (0, 2**32 - 1), "DATE": (0, 2**32 - 1),
}
REAL_TYPES = ("REAL", "LREAL")
# types whose arithmetic wraps *inside* expressions (register width); narrower integer types
# are computed in 32 bit and wrap when stored (CODESYS / TwinCAT behaviour)
WRAP_EXPR = {"DINT", "UDINT", "DWORD", "TIME", "LINT", "ULINT", "LWORD", "LTIME", "DT", "DATE"}
FB_FIELD_TYPES = {"ET": "TIME", "PT": "TIME", "CV": "INT", "PV": "INT"}
NOW = "__NOW"
CLOCK_FUNCS = ("TIME", "T_PLC_MS", "T_PLC_US")


def f32(x):
    """Round a Python float to IEC REAL (IEEE single precision), as the PLC stores it."""
    try:
        return struct.unpack("<f", struct.pack("<f", x))[0]
    except OverflowError:
        return math.copysign(math.inf, x)


def r32(val):
    c, s = val
    return (f32(c), s) if isinstance(c, float) else val


class _StructRef:
    """Marker value for whole-struct reads (struct assignment copies all fields)."""
    __slots__ = ("key",)

    def __init__(self, key):
        self.key = key

    def __eq__(self, other):
        return isinstance(other, _StructRef) and other.key == self.key

    def __hash__(self):
        return hash(self.key)


class _Return(Exception):
    pass


class _Exit(Exception):
    pass


class State:
    """Program state. Values are concolic pairs."""
    __slots__ = ("v", "fb")

    def __init__(self, v, fb):
        self.v = v
        self.fb = fb  # key -> (type_name, {field: pair})

    def copy(self):
        return State(dict(self.v), {k: (t, dict(f)) for k, (t, f) in self.fb.items()})

    def concrete(self):
        return State({k: (p[0], None) for k, p in self.v.items()},
                     {k: (t, {n: (p[0], None) for n, p in f.items()}) for k, (t, f) in self.fb.items()})

    def key(self, exclude_time=False, exclude=()):
        """Hashable concrete snapshot. exclude_time drops timer ET fields."""
        parts = [tuple(sorted((k, p[0]) for k, p in self.v.items() if k not in exclude))]
        for inst in sorted(self.fb):
            t, f = self.fb[inst]
            skip = FB_TYPES[t].TIME_FIELDS if exclude_time else ()
            parts.append((inst, tuple(sorted((n, p[0]) for n, p in f.items() if n not in skip))))
        return tuple(parts)

    def merge_concrete(self, other: "State"):
        """Keep symbolic parts of self, take concrete parts from other (a concrete snapshot)."""
        v = {k: (other.v[k][0], p[1]) for k, p in self.v.items()}
        fb = {}
        for inst, (t, f) in self.fb.items():
            of = other.fb[inst][1]
            fb[inst] = (t, {n: (of[n][0], p[1]) for n, p in f.items()})
        return State(v, fb)


class Interp:
    def __init__(self, prog, dt_ms=10, merge=True):
        self.prog = prog
        self.lib = prog.library or {prog.name: prog}
        self.dt = dt_ms
        self.merge = merge          # MultiSE-style value summaries for assignment-only IF/CASE
        self._mergeable_cache = {}
        self._sym = False
        self._hook = None
        self.clock_hook = None
        self.wrap = True            # modular integer semantics (always exact concretely)
        self.hunt_overflows = False # True: symbolic wrap everywhere + overflow checks as targets
        self.fp_events = False      # True: record REAL accumulator stalls / inexact INT->REAL
        self._last_add = None       # operands of the last REAL +/- (stall detection)
        self._ret_id = 0            # struct-valued function results (temporaries)
        self._struct_tgt_cache = {}
        self.div0 = False           # set when the current cycle divided by zero (PLC exception)
        self.oob = False            # set when the current cycle indexed an array out of bounds
        self.array_bounds = {}
        self._line = 0
        self._etypes = {}
        self.tt = prog.types or TypeTable()
        self.inputs = list(prog.inputs())
        self.in_types = {d.name: d.type for d in self.inputs}
        self.struct_insts = set()   # flat key prefixes of struct-typed variables
        self.global_alias = {}      # unqualified global name -> "GVL."
        for g, decls in self.tt.gvls.items():
            for d in decls:
                self.global_alias.setdefault(d.name, g + ".")
        self.temps = [v for v in prog.vars if v.kind == "VAR_TEMP"]
        self.types = {}             # flat key -> declared type
        self.user_insts = {}        # flat key prefix -> Pou
        self._fn_depth = 0
        self._res_cache = {}
        self._inp = {}
        self._prefix = ""
        from .parser import _calls
        self.clock_used = {c for p in self.lib.values() for c in _calls(p.body) if c in CLOCK_FUNCS}
        self._init = self._build_init()
        self.fb_insts = {k: t for k, (t, _) in self._init.fb.items()}
        self.timer_insts = [k for k, t in self.fb_insts.items() if t in TIMER_TYPES]
        self.output_keys = [d.name for d in prog.outputs() if d.name in self._init.v]
        # observable outputs also include globals the program writes (fieldbus images, HMI)
        self.output_keys += sorted(k for k in self._init.v if any(
            k == w or k.startswith(w + "[") or k.startswith(w + ".") for w in self._written_globals))

    # ------------------------------------------------------------------ state
    def base_type(self, typ):
        seen = 0
        while typ in self.tt.aliases and seen < 10:
            typ = self.tt.aliases[typ]
            seen += 1
        return typ

    def default_value(self, typ):
        typ = self.base_type(typ)
        if typ == "BOOL":
            return False
        if typ in REAL_TYPES:
            return 0.0
        if typ in self.tt.enums and self.tt.enums[typ]:
            return next(iter(self.tt.enums[typ].values()))
        return 0

    def _coerce(self, val, typ):
        if typ is None:
            return val
        if typ == "BOOL":
            return cval.to_bool(val)
        if typ in REAL_TYPES:
            val = val if isinstance(val[0], float) else cval.to_real(val)
            return r32(val) if self.base_type(typ) == "REAL" else val
        if isinstance(val[0], (bool, float)):
            val = cval.to_int(val)
        if self.wrap:
            val = self.wrap_to(val, self.base_type(typ))
        return val

    def wrap_to(self, val, typ):
        """Two's-complement / modular wrap of an integer value into the range of `typ`."""
        rng = INT_RANGES.get(typ)
        if rng is None or isinstance(val[0], (bool, float)):
            return val
        lo, hi = rng
        c, s = val
        if lo <= c <= hi and (s is None or not self.hunt_overflows):
            return val   # lazy (concolic) wrap: model the modulo only where it happened
        m = hi - lo + 1
        cw = (c - lo) % m + lo
        if s is None:
            return (cw, None)
        if self.hunt_overflows:
            # concolic wrap: keep the concrete wrap count (linear term instead of a modulo);
            # leaving the range is a separate soft target (_ov_check), so overflows are
            # still reachable, while the formulas stay in linear arithmetic
            w = (c - lo) // m
            return (cw, s - w * m if w else s)
        return (cw, (s - lo) % m + lo)

    def _ov_check(self, val, typ, rec, where, op="store"):
        """Record an overflow check as a soft branch ('OV', 'line:kind'). kind is 'signed'
        for signed types, 'unsigned-' for unsigned subtraction (the intended timestamp
        difference idiom, informational) and 'unsigned' otherwise."""
        rng = INT_RANGES.get(typ)
        if rng is None or isinstance(val[0], (bool, float)):
            return
        c, s = val
        lo, hi = rng
        over = not (lo <= c <= hi)
        if not over and (s is None or not self.hunt_overflows):
            return
        if not self.hunt_overflows:
            s = None     # report the concrete overflow, but do not chase it
        kind = "signed" if lo < 0 else ("unsigned-" if op == "-" else "unsigned")
        where = f"{where}:{kind}"
        inr = None if s is None else z3.And(s >= lo, s <= hi)
        rec.append((("OV", where), over, None if inr is None else (z3.Not(inr) if over else inr), True))

    def _bounds_check(self, arr, idx, rec):
        """Array index check. Out of bounds is a runtime fault on the PLC (or silent memory
        corruption without CheckBounds); recorded as ('OV', 'line:oob') and chased in hunting
        mode. Execution continues with the clamped index (TwinCAT CheckBounds semantics)."""
        c, s = idx
        c = int(c)
        b = self.array_bounds.get(arr)
        if b is None:
            return c
        lo, hi = b
        out = not (lo <= c <= hi)
        if out or (s is not None and self.hunt_overflows):
            expr = None
            if s is not None and self.hunt_overflows:
                si = z3.ToInt(s) if z3.is_real(s) else s
                inb = z3.And(si >= lo, si <= hi)
                expr = z3.Not(inb) if out else inb
            rec.append((("OV", f"{self._line}:oob"), out, expr, True))
            self.oob = self.oob or out
        return min(max(c, lo), hi)

    def _div_check(self, b, rec):
        """Division by zero raises a runtime exception on the PLC (the task stops). It is
        recorded like an overflow: ('OV', 'line:div0'), and chased in hunting mode."""
        c, s = b
        zero = (c == 0)
        if not zero and (s is None or not self.hunt_overflows):
            return
        self.div0 = self.div0 or zero
        expr = None
        if s is not None and self.hunt_overflows:
            expr = (s == 0) if zero else (s != 0)
        rec.append((("OV", f"{self._line}:div0"), zero, expr, True))

    def etype(self, e, st):
        """Static IEC type of an expression (None = untyped literal / unknown)."""
        key = id(e)
        if key in self._etypes:
            return self._etypes[key]
        t = None
        k = e[0]
        if k == "num":
            t = e[2] if len(e) > 2 else ("BOOL" if isinstance(e[1], bool) else
                                         "LREAL" if isinstance(e[1], float) else None)
        elif k == "ref":
            try:
                r = self.resolve(e[1], st, [])
                if r[0] == "v":
                    t = self.base_type(self.types.get(r[1]))
                elif r[0] == "in":
                    t = self.base_type(self.in_types.get(r[1]))
                elif r[0] == "fb":
                    t = FB_FIELD_TYPES.get(r[2], "BOOL")
                elif r[0] == "bit":
                    t = "BOOL"
            except Exception:
                t = None
        elif k == "call":
            f = e[1]
            if f in ("T_PLC_MS", "T_PLC_US"):
                t = "DWORD"
            elif f == "TIME":
                t = "TIME"
            elif "_TO_" in f:
                t = f.split("_TO_")[1]
            elif f in self.lib and self.lib[f].kind == "FUNCTION":
                t = self.lib[f].rettype
            elif e[2]:
                t = self.etype(e[2][-1][-1], st)
        elif k == "bin":
            if e[1] in ("=", "<>", "<", ">", "<=", ">="):
                t = "BOOL"
            else:
                ta, tb = self.etype(e[2], st), self.etype(e[3], st)
                t = ta or tb
        elif k in ("not", "neg"):
            t = self.etype(e[1], st)
        self._etypes[key] = t
        return t

    def _instantiate(self, pou, prefix, st, is_uut):
        self._instantiate_decls(pou.vars, prefix, st, is_uut)

    def _instantiate_decls(self, decls, prefix, st, is_uut):
        for d in decls:
            if is_uut and d.kind in ("VAR_INPUT", "VAR_IN_OUT"):
                continue
            key = prefix + d.name
            if d.location and d.location.startswith("%I"):
                self.env_inputs.append(VarDecl("VAR_INPUT", key, self.base_type(d.type), d.init))
            if d.dims:
                lo, hi = d.dims
                inits = d.init[1] if isinstance(d.init, tuple) and d.init[0] == "array" else None
                self.array_bounds[key] = (lo, hi)
                for i in range(lo, hi + 1):
                    k = f"{key}[{i}]"
                    if not self._instantiate_one(k, d.type, None, st, prefix):
                        val = C(self.default_value(d.type))
                        if inits and i - lo < len(inits):
                            val = self._coerce(self._const_eval(inits[i - lo], st, prefix), d.type)
                        st.v[k] = val
                        self.types[k] = self.base_type(d.type)
            else:
                self._instantiate_one(key, d.type, d.init, st, prefix, scalar=True)

    def _instantiate_one(self, key, typ, init, st, prefix, scalar=False):
        """Instantiate FB / user FB / struct at `key`; scalars only if scalar=True.
        Returns True if something non-scalar was created."""
        typ = self.base_type(typ)
        if typ in FB_TYPES:
            st.fb[key] = (typ, FB_TYPES[typ].init())
            return True
        if typ in self.lib and self.lib[typ].kind == "FUNCTION_BLOCK":
            self.user_insts[key] = self.lib[typ]
            self._instantiate(self.lib[typ], key + ".", st, False)
            return True
        if typ in self.tt.structs:
            self.struct_insts.add(key)
            self._instantiate_decls(self.tt.structs[typ], key + ".", st, False)
            return True
        if scalar:
            val = C(self.default_value(typ))
            if init is not None:
                val = self._coerce(self._const_eval(init, st, prefix), typ)
            st.v[key] = val
            self.types[key] = typ
        return False

    def _const_eval(self, e, st, prefix):
        try:
            old = self._prefix
        except AttributeError:
            old = ""
        self._prefix = prefix
        try:
            return self.eval(e, st, {}, [])
        except Exception:
            return C(0)
        finally:
            self._prefix = old

    def _build_init(self):
        st = State({NOW: C(0)}, {})
        self.types[NOW] = "TIME"
        self._prefix = ""
        self.env_inputs = []
        for g, decls in self.tt.gvls.items():
            self._instantiate_decls(decls, g + ".", st, False)
        self._instantiate(self.prog, "", st, True)
        self._detect_global_inputs(st)
        for d in self.env_inputs:   # environment inputs (AT %I*, never-written globals)
            st.v.pop(d.name, None)
            if d.name not in self.in_types:
                self.inputs.append(d)
                self.in_types[d.name] = d.type
        return st

    def _detect_global_inputs(self, st):
        """Globals that the program reads but never writes are driven by the environment
        (fieldbus, other tasks, HMI) and therefore become test inputs."""
        self._written_globals = set()
        if not self.tt.gvls:
            return
        written, read = set(), set()

        def key_of(lv):
            head = lv[0]
            if head in self.tt.gvls and len(lv) >= 2 and isinstance(lv[1], str):
                k, rest = f"{head}.{lv[1]}", lv[2:]
            elif head in self.global_alias:
                k, rest = self.global_alias[head] + head, lv[1:]
            else:
                return None
            for p in rest:
                if isinstance(p, tuple) and p[0] == "idx":
                    if p[1][0] == "num":
                        k = f"{k}[{int(p[1][1])}]"
                    else:
                        return k + "[*]"
                elif isinstance(p, tuple):
                    break           # bit access: the whole word is read/written
                else:
                    k = f"{k}.{p}"
            return k

        def walk_e(e):
            if not isinstance(e, tuple) or not e:
                return
            if e[0] == "ref":
                k = key_of(e[1])
                if k:
                    read.add(k)
                for p in e[1][1:]:
                    if isinstance(p, tuple) and p[0] == "idx":
                        walk_e(p[1])
                return
            for x in e[1:]:
                if isinstance(x, tuple):
                    walk_e(x)
                elif isinstance(x, list):
                    for y in x:
                        if isinstance(y, tuple):
                            walk_e(y)

        def walk_s(stmts):
            for s in stmts or []:
                if s[0] == "assign":
                    k = key_of(s[1])
                    if k:
                        written.add(k)
                    walk_e(s[2])
                elif s[0] == "call":
                    for a in s[2]:
                        if a[0] == "out":
                            k = key_of(a[2])
                            if k:
                                written.add(k)
                        else:
                            walk_e(a[-1])
                elif s[0] == "if":
                    for _, c, b in s[1]:
                        walk_e(c)
                        walk_s(b)
                    walk_s(s[2])
                elif s[0] == "case":
                    walk_e(s[1])
                    for _, _, b in s[2]:
                        walk_s(b)
                    walk_s(s[3])
                elif s[0] == "for":
                    walk_s(s[5])
                elif s[0] == "while":
                    walk_e(s[2])
                    walk_s(s[3])
                elif s[0] == "repeat":
                    walk_s(s[2])
                    walk_e(s[3])

        for p in self.lib.values():
            walk_s(p.body)
        wild = {k[:-3] for k in written if k.endswith("[*]")}
        self._written_globals = {k[:-3] if k.endswith("[*]") else k for k in written}
        for k in sorted(read):
            if k.endswith("[*]") or k in written or any(k.startswith(w + "[") for w in wild):
                continue
            if any(w.startswith(k + ".") or w.startswith(k + "[") for w in written):
                continue
            if k in st.v and not any(d.name == k for d in self.env_inputs):
                self.env_inputs.append(VarDecl("VAR_INPUT", k, self.types.get(k, "INT"), None))

    def init_state(self) -> State:
        return self._init.copy()

    def default_inputs(self):
        out = {}
        for d in self.inputs:
            val = self.default_value(d.type)
            if d.init is not None:
                val = self._coerce(self._const_eval(d.init, State({}, {}), ""), d.type)[0]
            out[d.name] = val
        return out

    def input_domain(self, name, sym):
        typ = self.base_type(self.in_types[name])
        if typ in self.tt.enums:
            return [z3.Or([sym == v for v in self.tt.enums[typ].values()])]
        if typ == "BOOL":
            return []
        if typ in REAL_TYPES:
            # the declared default always stays admissible (e.g. OUT_MAX : REAL := 1E37);
            # otherwise every solver-generated test would have to move it into the range
            d = self.default_inputs().get(name, 0.0)
            d = d if isinstance(d, float) and math.isfinite(d) else 0.0
            return [sym >= min(-1e9, d), sym <= max(1e9, d)]
        lo, hi = INT_RANGES.get(typ, (-2**31, 2**31 - 1))
        return [sym >= lo, sym <= hi]

    def input_sym(self, name, tag):
        typ = self.base_type(self.in_types[name])
        if typ == "BOOL":
            return z3.Bool(f"{name}@{tag}")
        if typ in REAL_TYPES:
            return z3.Real(f"{name}@{tag}")
        return z3.Int(f"{name}@{tag}")

    # ------------------------------------------------------------------ cycle
    def cycle(self, st: State, inputs: dict, rec: list, hook=None):
        """Execute one scan cycle in place. inputs: name -> pair. rec collects
        (bid, outcome, taken_expr_or_None, soft)."""
        inputs = dict(inputs)     # the program may write its inputs; the driver re-applies them
        st.v[NOW] = cval.ADD(st.v[NOW], C(self.dt))
        for d in self.temps:
            st.v[d.name] = C(self.default_value(d.type))
        self._hook = hook
        self.div0 = False
        self.oob = False
        for n, p in list(inputs.items()):
            if isinstance(p[0], float) and self.in_types.get(n) == "REAL":
                inputs[n] = r32(p)
        self._sym = any(p[1] is not None for p in inputs.values()) or any(
            p[1] is not None for p in st.v.values())
        self._prefix = ""
        self._inp = inputs
        try:
            self.exec_block(self.prog.body, st, rec)
        except _Return:
            pass

    def exec_block(self, stmts, st, rec):
        for s in stmts:
            self.exec_stmt(s, st, rec)

    def _branch(self, bid, cond, rec, soft=False):
        cond = cval.to_bool(cond)
        c, s = cond
        c = bool(c)
        rec.append((bid, c, None if s is None else (s if c else z3.Not(s)), soft))
        return c

    # ---- name resolution
    def resolve(self, lval, st, rec):
        """lvalue -> ('in', name) | ('v', key) | ('fb', inst, FIELD) | ('fbinst', key) | ('uinst', key)"""
        has_idx = any(isinstance(p, tuple) for p in lval)
        ck = (self._prefix, lval)
        if not has_idx and ck in self._res_cache:
            return self._res_cache[ck]
        head = lval[0]
        enum_val = None
        if head in self.tt.enums and len(lval) == 2 and isinstance(lval[1], str):
            enum_val = self.tt.enums[head].get(lval[1])
        if enum_val is not None:
            r = ("const", enum_val)
        elif self._prefix == "" and head in self._inp and len(lval) == 1:
            r = ("in", head)
        elif self._prefix == "" and head in self._inp and len(lval) == 2 and \
                isinstance(lval[1], tuple) and lval[1][0] == "bit":
            r = ("bit", head, lval[1][1])
        else:
            key = self._prefix + head
            local = key in st.v or key in st.fb or key in self.user_insts or \
                key in self.struct_insts or key in self._inp or \
                any(k.startswith(key + "[") or k.startswith(key + ".") for k in st.v) or \
                any(k.startswith(key + "[") for k in self._inp)
            if not local:
                if head in st.v or head in self.tt.gvls:
                    key = head  # global (e.g. __NOW) or GVL namespace
                elif head in self.global_alias:
                    key = self.global_alias[head] + head
                elif len(lval) == 1 and self.tt.enum_value(None, head) is not None:
                    r = ("const", self.tt.enum_value(None, head))
                    self._res_cache[ck] = r
                    return r
            bit = None
            for p in lval[1:]:
                if isinstance(p, tuple) and p[0] == "bit":
                    bit = p[1]
                elif isinstance(p, tuple):
                    idx = self._bounds_check(key, self.eval(p[1], st, rec), rec)
                    key = f"{key}[{idx}]"
                else:
                    key = f"{key}.{p}"
            if bit is not None:
                r = ("bit", key, bit)
            elif key in self._inp:
                r = ("in", key)
            elif key in st.v:
                r = ("v", key)
            elif key in st.fb:
                r = ("fbinst", key)
            elif key in self.user_insts:
                r = ("uinst", key)
            elif key in self.struct_insts:
                r = ("struct", key)
            else:
                inst, _, fld = key.rpartition(".")
                if inst in st.fb:
                    r = ("fb", inst, fld)
                else:
                    raise KeyError(f"unknown variable {key}")
        if not has_idx:
            self._res_cache[ck] = r
        return r

    def read(self, lval, st, rec):
        r = self.resolve(lval, st, rec)
        if r[0] == "in":
            return self._inp[r[1]]
        if r[0] == "const":
            return C(r[1])
        if r[0] in ("struct", "uinst"):
            return (_StructRef(r[1]), None)
        if r[0] == "v":
            return st.v[r[1]]
        if r[0] == "fb":
            return st.fb[r[1]][1][r[2]]
        if r[0] == "bit":
            c, s = st.v[r[1]] if r[1] in st.v else self._inp[r[1]]
            c = int(c)
            val = bool((c >> r[2]) & 1)
            if s is None:
                return (val, None)
            return (val, ((s / (2 ** r[2])) % 2) == 1)   # exact for non-negative integers
        raise TypeError(f"cannot read {lval}")

    def write(self, lval, val, st, rec):
        r = self.resolve(lval, st, rec)
        if r[0] == "v":
            typ = self.types.get(r[1])
            if self.wrap and typ is not None and not isinstance(val[0], (bool, float)):
                self._ov_check(val, self.base_type(typ), rec, self._line)
            st.v[r[1]] = self._coerce(val, typ)
        elif r[0] == "fb":
            st.fb[r[1]][1][r[2]] = val
        elif r[0] == "in":
            self._inp[r[1]] = val
        elif r[0] in ("struct", "uinst") and isinstance(val[0], _StructRef):
            self._struct_copy(val[0].key, r[1], st)
        elif r[0] == "bit":
            old = int(st.v[r[1]][0])
            b = bool(val[0])
            st.v[r[1]] = ((old | (1 << r[2])) if b else (old & ~(1 << r[2])), None)  # concretized
        else:
            raise TypeError(f"cannot assign {lval}")

    # ---- value summaries (state merging) for branches whose arms only assign variables
    def _mergeable(self, s):
        key = id(s)
        if key not in self._mergeable_cache:
            if s[0] == "if":
                bodies = [b for _, _, b in s[1]] + [s[2] or []]
            else:
                bodies = [b for _, _, b in s[2]] + [s[3] or []]
            self._mergeable_cache[key] = all(
                x[0] == "assign" and not any(isinstance(p, tuple) for p in x[1])
                for b in bodies for x in b)
        return self._mergeable_cache[key]

    def _struct_targets(self, s, st):
        """Does a mergeable IF/CASE assign a whole struct (or FB instance)? Those cannot be
        merged into ITE value summaries; the statement is then executed arm by arm."""
        key = (id(s), self._prefix)
        r = self._struct_tgt_cache.get(key)
        if r is None:
            bodies = ([b for _, _, b in s[1]] + [s[2] or []]) if s[0] == "if" else \
                     ([b for _, _, b in s[2]] + [s[3] or []])
            r = False
            for b in bodies:
                for x in b:
                    try:
                        if self.resolve(x[1], st, [])[0] in ("struct", "uinst", "fbinst"):
                            r = True
                    except KeyError:
                        r = True
            self._struct_tgt_cache[key] = r
        return r

    def _exec_merged(self, arms, els, st, rec):
        """arms: list of (bid, cond_pair, body). Concretely exact; assigned variables become
        ITE value summaries over all arms; branch records are 'soft' (negatable, but not added
        to later path conditions)."""
        conds = [cval.to_bool(c) for _, c, _ in arms]
        for (bid, _, _), c in zip(arms, conds):
            self._branch(bid, c, rec, soft=True)
            if c[0]:
                break
        outs, targets = [], []
        taken = next((i for i, c in enumerate(conds) if c[0]), len(arms))
        flags0 = (self.div0, self.oob)
        flags = flags0
        for i, body in enumerate([b for _, _, b in arms] + [els or []]):
            tmp = st.copy()
            arec = []
            self.div0, self.oob = flags0
            for x in body:
                if len(x) > 3:
                    self._line = x[3]
                self._assign(x, tmp, arec)
                if x[1] not in targets:
                    targets.append(x[1])
            outs.append(tmp)
            if i == taken:
                rec.extend(arec)
                flags = (self.div0, self.oob)
                continue
            # arm not taken concretely: its overflow checks become targets guarded by the
            # arm condition (outcome False concretely)
            if i < len(arms):
                g = conds[i][1]
            else:
                syms = [c[1] for c in conds]
                g = None if any(x is None for x in syms) else z3.Not(z3.Or(*syms)) if syms else None
            if g is None:
                continue
            for key, _over, expr, soft in arec:
                if isinstance(key, tuple) and expr is not None:
                    # expr describes the (hypothetical) arm execution; the event is reachable
                    # only together with the arm condition
                    ev = expr if _over else z3.Not(expr)
                    rec.append((key, False, z3.Not(z3.And(g, ev)), soft))
        self.div0, self.oob = flags
        for tgt in targets:
            val = self.read(tgt, outs[-1], rec)
            for k in range(len(arms) - 1, -1, -1):
                val = ITE(conds[k], self.read(tgt, outs[k], rec), val)
            self.write(tgt, val, st, rec)

    def _case_cond(self, sel, labels):
        cond = None
        for lab in labels:
            if lab[0] == "one":
                c = cval.binop("=", sel, C(lab[1]))
            elif lab[0] == "enum":
                v = self.tt.enum_value(lab[1], lab[2])
                if v is None:   # a named constant: evaluate it
                    v = self.read((lab[1], lab[2]) if lab[1] else (lab[2],), self._st, [])[0]
                c = cval.binop("=", sel, C(v))
            else:
                c = cval.AND(cval.binop(">=", sel, C(lab[1])), cval.binop("<=", sel, C(lab[2])))
            cond = c if cond is None else cval.OR(cond, c)
        return cond

    def _assign(self, s, st, rec):
        if self.fp_events and s[2][0] == "bin" and s[2][1] in ("+", "-"):
            self._last_add = None
            val = self.eval(s[2], st, rec)
            self._stall_check(s, self._last_add, rec)
            self.write(s[1], val, st, rec)
        else:
            self.write(s[1], self.eval(s[2], st, rec), st, rec)

    def _stall_check(self, s, last, rec):
        """REAL accumulator stall: `x := x + e` (or `e + x`, `x - e`) with e <> 0 leaves x
        unchanged because e is below half an ulp of x (absorption). From then on the
        accumulator (totalizer, integrator, run-time meter) silently stops counting.
        Recorded like an overflow: ('OV', 'line:stall')."""
        e = s[2]
        if last is None or last[0] is not e:
            return
        _, a, b, r = last
        acc = ("ref", s[1])
        if e[2] == acc:
            x, inc = a, b
        elif e[3] == acc and e[1] == "+":
            x, inc = b, a
        else:
            return
        xc, ic = x[0], inc[0]
        if not isinstance(xc, float) or isinstance(ic, bool) or not math.isfinite(xc) \
                or not math.isfinite(float(ic)):
            return
        if ic != 0 and r[0] == xc:
            rec.append((("OV", f"{self._line}:stall"), True, None, True))
        if self.hunt_overflows:
            # activation target: "this accumulator is being fed" (increment <> 0). It is
            # linear in the inputs, so the solver can switch an accumulator on; the engine
            # then holds those inputs long enough for the stall (stall_holds).
            expr = None
            if inc[1] is not None:
                expr = (inc[1] != 0) if ic != 0 else (inc[1] == 0)
            rec.append((("ACT", f"{self._line}:accum"), ic != 0, expr, True))

    def _inexact_check(self, val, rec):
        """INT -> REAL conversion of an integer that single precision cannot represent
        (|v| > 2^24, e.g. a millisecond clock after 4.66 h): ('OV', 'line:inexact')."""
        c, s = val
        if isinstance(c, (bool, float)):
            return
        over = abs(c) > 2 ** 24 and float(f32(float(c))) != c
        if not over and (s is None or not self.hunt_overflows):
            return
        if not self.hunt_overflows:
            s = None
        inr = None if s is None else z3.And(s >= -2 ** 24, s <= 2 ** 24)
        rec.append((("OV", f"{self._line}:inexact"), over,
                    None if inr is None else (z3.Not(inr) if over else inr), True))

    # ---- statements
    def exec_stmt(self, s, st, rec):
        kind = s[0]
        if kind == "assign":
            if len(s) > 3:
                self._line = s[3]
            self._assign(s, st, rec)
        elif kind == "call":
            self._call_stmt(s[1], s[2], st, rec)
        elif kind == "if":
            if self.merge and self._sym and self._mergeable(s) and not self._struct_targets(s, st):
                arms = [(bid, self.eval(c, st, rec), body) for bid, c, body in s[1]]
                self._exec_merged(arms, s[2], st, rec)
                return
            for bid, cond, body in s[1]:
                if self._branch(bid, self.eval(cond, st, rec), rec):
                    self.exec_block(body, st, rec)
                    return
            if s[2] is not None:
                self.exec_block(s[2], st, rec)
        elif kind == "case":
            sel = self.eval(s[1], st, rec)
            self._st = st
            arms = [(bid, self._case_cond(sel, labels), body) for bid, labels, body in s[2]]
            if self.merge and self._sym and self._mergeable(s) and not self._struct_targets(s, st):
                self._exec_merged(arms, s[3], st, rec)
                return
            for bid, cond, body in arms:
                if self._branch(bid, cond, rec):
                    self.exec_block(body, st, rec)
                    return
            if s[3] is not None:
                self.exec_block(s[3], st, rec)
        elif kind == "for":
            _, var, lo, hi, step, body = s
            i = int(self.eval(lo, st, rec)[0])
            h = int(self.eval(hi, st, rec)[0])
            stp = 1 if step is None else int(self.eval(step, st, rec)[0])
            n = 0
            try:
                while (i <= h if stp > 0 else i >= h) and n < 10000:
                    self.write((var,), C(i), st, rec)   # loop bounds are concretized
                    self.exec_block(body, st, rec)
                    i += stp
                    n += 1
            except _Exit:
                pass
        elif kind == "while":
            n = 0
            try:
                while n < 10000 and self._branch(s[1], self.eval(s[2], st, rec), rec):
                    self.exec_block(s[3], st, rec)
                    n += 1
            except _Exit:
                pass
        elif kind == "repeat":
            n = 0
            try:
                while True:
                    self.exec_block(s[2], st, rec)
                    n += 1
                    if n >= 10000 or self._branch(s[1], self.eval(s[3], st, rec), rec):
                        break
            except _Exit:
                pass
        elif kind == "return":
            raise _Return()
        elif kind == "exit":
            raise _Exit()
        else:
            raise NotImplementedError(kind)

    def _call_stmt(self, lval, args, st, rec):
        if len(lval) == 1 and lval[0] not in st.fb and (self._prefix + lval[0]) not in st.fb \
                and (self._prefix + lval[0]) not in self.user_insts:
            self.call(lval[0], args, st, rec)   # function called as a statement
            return
        r = self.resolve(lval, st, rec)
        if r[0] == "fbinst":
            typ, fields = st.fb[r[1]]
            for a in args:
                if a[0] == "in":
                    fields[a[1]] = self.eval(a[2], st, rec)
            FB_TYPES[typ].step(fields, self.dt, st.v[NOW])
            if self._hook is not None:
                self._hook(r[1], typ, fields)
            for a in args:
                if a[0] == "out":
                    self.write(a[2], fields[a[1]], st, rec)
        elif r[0] == "uinst":
            key = r[1]
            pou = self.user_insts[key]
            for a in args:
                if a[0] == "in":
                    k = f"{key}.{a[1]}"
                    st.v[k] = self._coerce(self.eval(a[2], st, rec), self.types.get(k))
            old = self._prefix
            self._prefix = key + "."
            try:
                self.exec_block(pou.body, st, rec)
            except _Return:
                pass
            finally:
                self._prefix = old
            inouts = {d.name for d in pou.vars if d.kind == "VAR_IN_OUT"}
            for a in args:
                if a[0] == "out":
                    self.write(a[2], st.v[f"{key}.{a[1]}"], st, rec)
                elif a[0] == "in" and a[1] in inouts and a[2][0] == "ref":
                    # VAR_IN_OUT is by reference: copy the callee's value back (copy-in/out)
                    self.write(a[2][1], st.v[f"{key}.{a[1]}"], st, rec)
        else:
            raise TypeError(f"not callable: {lval}")

    # ------------------------------------------------------------------ expressions
    def eval(self, e, st, rec, _unused=None):
        k = e[0]
        if k == "num":
            return C(e[1])
        if k == "ref":
            return self.read(e[1], st, rec)
        if k == "not":
            return cval.NOT(self.eval(e[1], st, rec))
        if k == "neg":
            return cval.NEG(self.eval(e[1], st, rec))
        if k == "bin":
            a, b = self.eval(e[2], st, rec), self.eval(e[3], st, rec)
            if e[1] in ("/", "MOD"):
                self._div_check(b, rec)
            r = cval.binop(e[1], a, b)
            if isinstance(r[0], float) and self.etype(e, st) == "REAL":
                r = r32(r)      # REAL arithmetic is single precision on the PLC
            if self.fp_events and e[1] in ("+", "-") and isinstance(r[0], float):
                self._last_add = (e, a, b, r)
            if self.wrap and e[1] in ("+", "-", "*") and type(r[0]) is int:
                t = self.etype(e, st)
                if t in WRAP_EXPR:
                    self._ov_check(r, t, rec, self._line, e[1])
                    r = self.wrap_to(r, t)
            return r
        if k == "call":
            return self.call(e[1], e[2], st, rec)
        raise NotImplementedError(k)

    def call(self, f, args, st, rec):
        if f in CLOCK_FUNCS:
            now = st.v[NOW]
            if self.clock_hook is not None:
                now = self.clock_hook(now)
            val = cval.MUL(now, C(1000)) if f == "T_PLC_US" else now
            return self.wrap_to(val, "DWORD" if f != "TIME" else "TIME") if self.wrap else val
        if f in self.lib and self.lib[f].kind == "FUNCTION" and f not in _BUILTIN_OVERRIDES:
            return self._call_user_function(self.lib[f], args, st, rec)
        a = [self.eval(x[-1], st, rec) for x in args if x[0] != "out"]
        if "_TO_" in f and len(a) == 1 and self.wrap:
            # X_TO_Y first truncates its argument to the source type X (TwinCAT evaluates
            # WORD - WORD in 32 bit; WORD_TO_DWORD(X - Y) then sees the WORD value)
            src = f.split("_TO_")[0]
            if src in INT_RANGES and not isinstance(a[0][0], (bool, float)):
                a[0] = self.wrap_to(a[0], src)
            dst = f.split("_TO_")[1]
            if dst == "REAL" and self.fp_events:
                self._inexact_check(a[0], rec)
            if dst in INT_RANGES and isinstance(a[0][0], float) and not isinstance(a[0][0], bool):
                # REAL -> integer conversion of a value outside the 32-bit range (64-bit for
                # L-types), NaN or inf raises an FPU "invalid operation" exception on
                # TwinCAT (RTSEXCPT 0x154, observed on the runtime); the task stops
                c = a[0][0]
                wide = dst in ("LINT", "ULINT", "LWORD")
                lo, hi = (-2 ** 63, 2 ** 64) if wide else (-2 ** 31, 2 ** 32)
                bad = not (math.isfinite(c) and lo <= round(c) < hi)
                if bad:
                    self.div0 = True
                    rec.append((("OV", f"{self._line}:fpu"), True, None, True))
        return _builtin(f, a)

    def _call_user_function(self, pou, args, st, rec):
        self._fn_depth += 1
        if self._fn_depth > 50:
            raise RecursionError(pou.name)
        prefix = f"__F{self._fn_depth}."
        ins = [d for d in pou.vars if d.kind in ("VAR_INPUT", "VAR_IN_OUT")]
        vals = {}
        pos = 0
        for a in args:
            if a[0] == "in":
                vals[a[1]] = self.eval(a[2], st, rec)
            elif a[0] == "pos":
                if pos < len(ins):
                    vals[ins[pos].name] = self.eval(a[1], st, rec)
                pos += 1
        created = []
        for d in pou.vars:
            if d.type in FB_TYPES or d.dims:
                if d.dims:
                    lo, hi = d.dims
                    inits = d.init[1] if isinstance(d.init, tuple) and d.init[0] == "array" else None
                    self.array_bounds[f"{prefix}{d.name}"] = (lo, hi)
                    for i in range(lo, hi + 1):
                        k = f"{prefix}{d.name}[{i}]"
                        st.v[k] = C(self.default_value(d.type))
                        if inits and i - lo < len(inits):
                            st.v[k] = self._coerce(self.eval(inits[i - lo], st, rec), d.type)
                        self.types[k] = d.type
                        created.append(k)
                continue
            k = prefix + d.name
            if self.base_type(d.type) in self.tt.structs:
                # struct parameter (by value) or struct local
                self._instantiate_one(k, d.type, None, st, prefix)
                created += [x for x in st.v if x.startswith(k + ".")]
                if d.name in vals and isinstance(vals[d.name][0], _StructRef):
                    self._struct_copy(vals[d.name][0].key, k, st)
                continue
            self.types[k] = d.type
            if d.name in vals:
                st.v[k] = self._coerce(vals[d.name], d.type)
            elif d.init is not None:
                st.v[k] = self._coerce(self.eval(d.init, st, rec), d.type)
            else:
                st.v[k] = C(self.default_value(d.type))
            created.append(k)
        rk = prefix + pou.name
        ret_struct = self.base_type(pou.rettype) in self.tt.structs
        if ret_struct:
            self._instantiate_one(rk, pou.rettype, None, st, prefix)
            created += [x for x in st.v if x.startswith(rk + ".")]
        else:
            st.v[rk] = C(self.default_value(pou.rettype))
            self.types[rk] = pou.rettype
            created.append(rk)
        old, oldinp = self._prefix, self._inp
        self._prefix = prefix
        self._inp = {}
        try:
            self.exec_block(pou.body, st, rec)
        except _Return:
            pass
        finally:
            self._prefix, self._inp = old, oldinp
            self._fn_depth -= 1
        if ret_struct:
            # struct result: moved to a temporary that the consuming assignment (or
            # parameter copy) removes again
            self._ret_id += 1
            tmp = f"__RET{self._ret_id}"
            self._struct_copy(rk, tmp, st)
            res = (_StructRef(tmp), None)
        else:
            res = st.v[rk]
        for k in created:
            st.v.pop(k, None)
        return res

    def _struct_copy(self, src, dst, st):
        for k in [k for k in st.v if k.startswith(src + ".")]:
            st.v[dst + k[len(src):]] = st.v[k]
            if src.startswith("__RET"):
                del st.v[k]


_BUILTIN_OVERRIDES = set(CLOCK_FUNCS)


def _builtin(f, a):
    if f == "ABS":
        return ITE(cval.binop("<", a[0], C(0)), cval.NEG(a[0]), a[0])
    if f == "MIN":
        r = a[0]
        for x in a[1:]:
            r = cval.MIN(r, x)
        return r
    if f == "MAX":
        r = a[0]
        for x in a[1:]:
            r = cval.MAX(r, x)
        return r
    if f == "LIMIT":
        return cval.MIN(cval.MAX(a[1], a[0]), a[2])
    if f == "SEL":
        return ITE(cval.to_bool(a[0]), a[2], a[1])
    if f == "MUX":
        k = int(a[0][0])
        return a[1 + k] if 0 <= k < len(a) - 1 else a[-1]
    if f == "MOVE":
        return a[0]
    if f in ("SHL", "SHR"):
        return cval.shift(f, cval.to_int(a[0]), int(a[1][0]))
    if f in ("ROL", "ROR"):
        x, n = int(a[0][0]), int(a[1][0])
        return C(x << n if f == "ROL" else x >> n)
    if f == "TRUNC" or f.endswith("_TRUNC_INT") or f == "TRUNC_INT":
        return cval.to_int(a[0])
    if f in ("SQRT", "EXP", "LN", "LOG", "SIN", "COS", "TAN", "ASIN", "ACOS", "ATAN"):
        fn = {"SQRT": math.sqrt, "EXP": math.exp, "LN": math.log, "LOG": math.log10,
              "SIN": math.sin, "COS": math.cos, "TAN": math.tan, "ASIN": math.asin,
              "ACOS": math.acos, "ATAN": math.atan}[f]
        try:
            return C(fn(float(a[0][0])))
        except (ValueError, OverflowError):
            return C(0.0)
    if f == "EXPT":
        try:
            return C(float(a[0][0]) ** float(a[1][0]))
        except (OverflowError, ZeroDivisionError):
            return C(0.0)
    if "_TO_" in f:
        dst = f.split("_TO_")[1]
        if dst == "BOOL":
            return cval.to_bool(a[0])
        if dst == "REAL":
            return r32(cval.to_real(a[0]))
        if dst in REAL_TYPES:
            return cval.to_real(a[0])
        if isinstance(a[0][0], float):
            c, s = a[0]  # REAL_TO_INT rounds to nearest, ties to even (x86 cvtsd2si, as on TwinCAT)
            ci = int(round(c)) if math.isfinite(c) else 0
            if s is None:
                return C(ci)
            return (ci, z3.If(s >= 0, z3.ToInt(s + 0.5), -z3.ToInt(-s + 0.5)))
        if isinstance(a[0][0], bool):
            return cval.to_int(a[0])
        return a[0]
    raise NotImplementedError(f"function {f}")
