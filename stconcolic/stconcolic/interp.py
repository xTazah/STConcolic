"""Concolic interpreter for one PLC scan cycle of an ST program."""
from __future__ import annotations

import z3

from . import cval
from .cval import C, ITE
from .fblib import FB_TYPES, TIMER_TYPES

INT_RANGES = {
    "SINT": (-128, 127), "USINT": (0, 255), "BYTE": (0, 255),
    "INT": (-32768, 32767), "UINT": (0, 65535), "WORD": (0, 65535),
    "DINT": (-2**31, 2**31 - 1), "UDINT": (0, 2**32 - 1), "DWORD": (0, 2**32 - 1),
    "TIME": (0, 2**31 - 1), "REAL": (-2**31, 2**31 - 1), "LREAL": (-2**31, 2**31 - 1),
}


class State:
    """Program state = user variables + FB instance fields. Values are concolic pairs."""
    __slots__ = ("v", "fb")

    def __init__(self, v, fb):
        self.v = v
        self.fb = fb  # inst -> (type_name, {field: pair})

    def copy(self):
        return State(dict(self.v), {k: (t, dict(f)) for k, (t, f) in self.fb.items()})

    def concrete(self):
        return State({k: (p[0], None) for k, p in self.v.items()},
                     {k: (t, {n: (p[0], None) for n, p in f.items()}) for k, (t, f) in self.fb.items()})

    def key(self, exclude_time=False):
        """Hashable concrete snapshot. exclude_time drops timer ET (used for stutter detection)."""
        parts = [tuple(sorted((k, p[0]) for k, p in self.v.items()))]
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
        self.merge = merge          # MultiSE-style value summaries for assignment-only IF/CASE
        self._mergeable_cache = {}
        self._sym = False
        self.dt = dt_ms
        self.inputs = [v for v in prog.vars if v.kind == "VAR_INPUT"]
        self.temps = [v for v in prog.vars if v.kind == "VAR_TEMP"]
        self.fb_insts = {v.name: v.type for v in prog.vars if v.type in FB_TYPES}
        self.timer_insts = [n for n, t in self.fb_insts.items() if t in TIMER_TYPES]

    # ------------------------------------------------------------------ state
    def default_value(self, typ):
        return False if typ == "BOOL" else 0

    def init_state(self) -> State:
        v, fb = {}, {}
        for d in self.prog.vars:
            if d.kind == "VAR_INPUT":
                continue
            if d.type in FB_TYPES:
                fb[d.name] = (d.type, FB_TYPES[d.type].init())
            else:
                val = self.default_value(d.type)
                if d.init is not None:
                    val = self.eval(d.init, State({}, {}), {}, None)[0]
                v[d.name] = C(val)
        return State(v, fb)

    def default_inputs(self):
        out = {}
        for d in self.inputs:
            val = self.default_value(d.type)
            if d.init is not None:
                val = self.eval(d.init, State({}, {}), {}, None)[0]
            out[d.name] = val
        return out

    def input_domain(self, name, sym):
        typ = next(d.type for d in self.inputs if d.name == name)
        if typ == "BOOL":
            return []
        lo, hi = INT_RANGES.get(typ, (-2**31, 2**31 - 1))
        return [sym >= lo, sym <= hi]

    def input_sym(self, name, tag):
        typ = next(d.type for d in self.inputs if d.name == name)
        return z3.Bool(f"{name}@{tag}") if typ == "BOOL" else z3.Int(f"{name}@{tag}")

    # ------------------------------------------------------------------ cycle
    def cycle(self, st: State, inputs: dict, rec: list, hook=None):
        """Execute one scan cycle in place. inputs: name -> pair. rec collects
        (bid, outcome, taken_expr_or_None)."""
        for d in self.temps:
            st.v[d.name] = C(self.default_value(d.type))
        self._hook = hook
        self._sym = any(p[1] is not None for p in inputs.values())
        self.exec_block(self.prog.body, st, inputs, rec)

    def exec_block(self, stmts, st, inp, rec):
        for s in stmts:
            self.exec_stmt(s, st, inp, rec)

    def _branch(self, bid, cond, rec, soft=False):
        c, s = cond
        c = bool(c)
        rec.append((bid, c, None if s is None else (s if c else z3.Not(s)), soft))
        return c

    # ---- value summaries (state merging) for branches whose arms only assign variables
    def _mergeable(self, s):
        key = id(s)
        if key not in self._mergeable_cache:
            if s[0] == "if":
                bodies = [b for _, _, b in s[1]] + [s[2] or []]
            else:
                bodies = [b for _, _, b in s[2]] + [s[3] or []]
            self._mergeable_cache[key] = all(x[0] == "assign" for b in bodies for x in b)
        return self._mergeable_cache[key]

    def _get(self, st, tgt):
        return st.v[tgt[0]] if len(tgt) == 1 else st.fb[tgt[0]][1][tgt[1]]

    def _set(self, st, tgt, val):
        if len(tgt) == 1:
            st.v[tgt[0]] = val
        else:
            st.fb[tgt[0]][1][tgt[1]] = val

    def _exec_merged(self, arms, els, st, inp, rec):
        """arms: list of (bid, cond_pair, body). Executes concretely-correct, but assigned
        variables become ITE value summaries over all arms; branch records are 'soft'
        (negatable, but not added to later path conditions)."""
        conds = [c for _, c, _ in arms]
        # coverage / negation records for the conditions evaluated by concrete semantics
        for bid, c, _ in arms:
            self._branch(bid, c, rec, soft=True)
            if c[0]:
                break
        outs = []
        targets = []
        for body in [b for _, _, b in arms] + [els or []]:
            tmp = st.copy()
            for x in body:
                self._set(tmp, x[1], self.eval(x[2], tmp, inp, rec))
                if tuple(x[1]) not in targets:
                    targets.append(tuple(x[1]))
            outs.append(tmp)
        for tgt in targets:
            val = self._get(outs[-1], tgt)
            for k in range(len(arms) - 1, -1, -1):
                val = ITE(conds[k], self._get(outs[k], tgt), val)
            self._set(st, tgt, val)

    def exec_stmt(self, s, st, inp, rec):
        kind = s[0]
        if kind == "assign":
            val = self.eval(s[2], st, inp, rec)
            tgt = s[1]
            if len(tgt) == 1:
                st.v[tgt[0]] = val
            else:
                st.fb[tgt[0]][1][tgt[1]] = val
        elif kind == "fbcall":
            inst = s[1]
            typ, fields = st.fb[inst]
            for pname, e in s[2]:
                fields[pname.upper()] = self.eval(e, st, inp, rec)
            FB_TYPES[typ].step(fields, self.dt)
            if self._hook is not None:
                self._hook(inst, typ, fields)
        elif kind == "if":
            if self.merge and self._sym and self._mergeable(s):
                arms = [(bid, self.eval(c, st, inp, rec), body) for bid, c, body in s[1]]
                self._exec_merged(arms, s[2], st, inp, rec)
                return
            for bid, cond, body in s[1]:
                if self._branch(bid, self.eval(cond, st, inp, rec), rec):
                    self.exec_block(body, st, inp, rec)
                    return
            if s[2] is not None:
                self.exec_block(s[2], st, inp, rec)
        elif kind == "case":
            sel = self.eval(s[1], st, inp, rec)
            arms = [(bid, self._case_cond(sel, labels), body) for bid, labels, body in s[2]]
            if self.merge and self._sym and self._mergeable(s):
                self._exec_merged(arms, s[3], st, inp, rec)
                return
            for bid, cond, body in arms:
                if self._branch(bid, cond, rec):
                    self.exec_block(body, st, inp, rec)
                    return
            if s[3] is not None:
                self.exec_block(s[3], st, inp, rec)
        elif kind == "for":
            _, var, lo, hi, step, body = s
            i = self.eval(lo, st, inp, rec)[0]
            h = self.eval(hi, st, inp, rec)[0]
            stp = 1 if step is None else self.eval(step, st, inp, rec)[0]
            n = 0
            while (i <= h if stp > 0 else i >= h) and n < 10000:
                st.v[var] = C(i)  # loop bounds are concretized
                self.exec_block(body, st, inp, rec)
                i += stp
                n += 1
        else:
            raise NotImplementedError(kind)

    def _case_cond(self, sel, labels):
        cond = None
        for lab in labels:
            if lab[0] == "one":
                c = cval.binop("=", sel, C(lab[1]))
            else:
                c = cval.AND(cval.binop(">=", sel, C(lab[1])), cval.binop("<=", sel, C(lab[2])))
            cond = c if cond is None else cval.OR(cond, c)
        return cond

    # ------------------------------------------------------------------ expressions
    def eval(self, e, st, inp, rec):
        k = e[0]
        if k == "num" or k == "bool":
            return C(e[1])
        if k == "ref":
            names = e[1]
            if len(names) == 1:
                n = names[0]
                if n in inp:
                    return inp[n]
                if n in st.v:
                    return st.v[n]
                raise KeyError(f"unknown variable {n}")
            return st.fb[names[0]][1][names[1].upper()]
        if k == "not":
            a = self.eval(e[1], st, inp, rec)
            if isinstance(a[0], bool):
                return cval.NOT(a)
            return (~a[0], None if a[1] is None else -a[1] - 1)
        if k == "neg":
            return cval.NEG(self.eval(e[1], st, inp, rec))
        if k == "bin":
            return cval.binop(e[1], self.eval(e[2], st, inp, rec), self.eval(e[3], st, inp, rec))
        if k == "call":
            args = [self.eval(a, st, inp, rec) for a in e[2]]
            return self.call(e[1], args)
        raise NotImplementedError(k)

    def call(self, f, a):
        if f == "ABS":
            return ITE(cval.binop("<", a[0], C(0)), cval.NEG(a[0]), a[0])
        if f == "MIN":
            return cval.MIN(a[0], a[1])
        if f == "MAX":
            return cval.MAX(a[0], a[1])
        if f == "LIMIT":
            return cval.MIN(cval.MAX(a[1], a[0]), a[2])
        if f == "SEL":
            return ITE(a[0], a[2], a[1])
        if "_TO_" in f:
            src = a[0]
            if isinstance(src[0], bool) and not f.endswith("_TO_BOOL"):
                return ITE(src, C(1), C(0))
            if f.endswith("_TO_BOOL") and not isinstance(src[0], bool):
                return cval.binop("<>", src, C(0))
            return src
        raise NotImplementedError(f"function {f}")
