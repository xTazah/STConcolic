"""Run-specific convexity check guarding concrete fast-forward and lasso acceleration.

Fast-forward (and lasso skipping) checks only the end point of a stutter run (period
sequence). That is exact only if, restricted to the run, every branch outcome is a convex
function of the step index k (its truth set and its false set are intervals): then "same
path at step 0 and step j" implies "same path at every step in between".

Unlike monotone.py (purely static), this analysis is seeded with the run itself: the start
value of every stored integer evolves affinely with the observed per-step delta, so
counters (`cnt := cnt + 1`) are seen as time-dependent and differences of quantities that
grow at the same rate (`T_PLC_MS() - last`) are recognised as constant.

Abstract values (flow-insensitive over the program, join over reaching assignments; sound
because the path, hence the defining expression at each read, is fixed during the run):
    ('a', r)   affine in k with exact rate r (r = 0: constant during the run)
    'up' / 'down' / 'mono'   monotone numeric (non-decreasing / non-increasing / unknown)
    'inc' / 'dec' / 'bmono'  boolean F..FT..T / T..TF..F / one of the two
    'conv'     boolean whose truth set is an interval (false set is not!)
    'bad'      anything else
Branch, loop and CASE conditions must be constant, 'inc', 'dec' or 'bmono'.
"""
from __future__ import annotations

import re

from .fblib import FB_TYPES
from .interp import CLOCK_FUNCS, INT_RANGES

CONST = ("a", 0)
_NUM_DIR = {"up": "+", "down": "-", "mono": "?"}
STRICT_STORES = True     # see RateAnalysis.assign; False = behaviour before 2026-11-30
NARROW_INTS = {"SINT", "USINT", "BYTE", "INT", "UINT", "WORD"}
MONO_FUNCS = {"SQRT", "EXP", "LN", "LOG", "TRUNC", "INT", "FLOOR", "CEIL", "ROUND"}


def _is_aff(x):
    return isinstance(x, tuple)


def _dir(x):
    if _is_aff(x):
        return "0" if x[1] == 0 else ("+" if x[1] > 0 else "-")
    return _NUM_DIR.get(x, "bad")


def _from_dirs(ds):
    ds = set(ds) - {"0"}
    if "bad" in ds:
        return "bad"
    if not ds:
        return CONST
    if ds == {"+"}:
        return "up"
    if ds == {"-"}:
        return "down"
    return "mono"


def _numeric(x):
    return _is_aff(x) or x in ("up", "down", "mono")


def join(a, b):
    if a is None:
        return b
    if b is None or a == b:
        return a
    if a == "bad" or b == "bad":
        return "bad"
    if _numeric(a) and _numeric(b):
        return _from_dirs([_dir(a), _dir(b)])
    # booleans (CONST doubles as constant boolean)
    s = {a, b} - {CONST}
    if len(s) == 1:
        return s.pop()
    if s <= {"inc", "dec", "bmono"}:
        return "bmono"
    if s <= {"inc", "dec", "bmono", "conv"}:
        return "conv"
    return "bad"


def _numeric_strict(x):
    return _numeric(x) and not (_is_aff(x) and x[1] == 0)


def _scale(x, c):
    if _is_aff(x):
        return ("a", x[1] * c)
    if c == 0:
        return CONST
    if x in ("up", "down"):
        return x if c > 0 else ("down" if x == "up" else "up")
    return x


def _add(x, y):
    if _is_aff(x) and _is_aff(y):
        return ("a", x[1] + y[1])
    if not (_numeric(x) and _numeric(y)):
        return "bad"
    if _is_aff(x) and x[1] == 0:
        return y
    if _is_aff(y) and y[1] == 0:
        return x
    dx, dy = _dir(x), _dir(y)
    if dx == dy and dx in "+-":
        return "up" if dx == "+" else "down"
    return "bad"


def _cmp(d, op):
    """Kind of (d op 0) where d = lhs - rhs."""
    if d == "bad" or not _numeric(d):
        return "bad"
    if _is_aff(d) and d[1] == 0:
        return CONST
    if op in ("=",):
        return "conv"
    if op == "<>":
        return "bad"
    dd = _dir(d)
    if dd == "?":
        return "bmono"
    up = dd == "+"
    if op in (">", ">="):
        return "inc" if up else "dec"
    return "dec" if up else "inc"


def _not(x):
    if x == CONST:
        return CONST
    return {"inc": "dec", "dec": "inc", "bmono": "bmono"}.get(x, "bad")


def _and(x, y):
    if _numeric_strict(x) or _numeric_strict(y):
        return "bad"                      # bitwise AND of a moving number
    if x == "bad" or y == "bad":
        return "bad"
    if x == CONST:
        return y
    if y == CONST:
        return x
    if x == y and x in ("inc", "dec"):
        return x
    return "conv"


def _or(x, y):
    if _numeric_strict(x) or _numeric_strict(y):
        return "bad"
    if x == CONST:
        return y
    if y == CONST:
        return x
    if x == y and x in ("inc", "dec"):
        return x
    return "bad"


def _strip(k):
    return re.sub(r"\[[^\]]*\]", "", k)


class RateAnalysis:
    def __init__(self, it, deltas, clock_rate, fb_in_delta, path=None):
        """it: Interp; deltas: {flat key: per-step delta} for stored ints and (lasso) FB
        fields 'inst.FIELD'; clock_rate: ms per step; fb_in_delta: FB fields absent from
        `deltas` are constant (lasso) rather than 'up' for ET (fast-forward)."""
        self.it = it
        self.taken = None                 # bid -> outcomes seen in the run (path pruning)
        if path is not None:
            self.taken = {}
            for b, o in path:
                if not isinstance(b, tuple):
                    self.taken.setdefault(b, set()).add(o)
        self.lib = it.lib
        self.uut = it.prog.name
        self.clock_rate = clock_rate
        self.fb_in_delta = fb_in_delta
        self.decl = {p.name: {d.name: d for d in p.vars} for p in self.lib.values()}
        self.globals = set(it.global_alias)
        self.K = {}
        self.reasons = []
        # seeds: (pou, path) and global suffix table
        self.seed = {}
        self.suffix = {}
        # REAL/LREAL accumulators (float deltas): (pou, path) -> rate, None if ambiguous.
        # Inside one binade `x := x + c` is exactly affine on the mantissa; any other way of
        # producing a moving float (x * 1.01, a rounded product, ...) is not, so every
        # assignment to such a variable must be an accumulation by a run-constant or a copy.
        self.facc = {}
        self.loop = 0
        insts = sorted(it.user_insts.items(), key=lambda kv: -len(kv[0]))
        for k, d in deltas.items():
            v = ("a", d)
            sk = _strip(k)
            pou, path = self.uut, sk
            for pre, p in insts:
                if sk.startswith(_strip(pre) + "."):
                    pou, path = p.name, sk[len(_strip(pre)) + 1:]
                    break
            self.seed[(pou, path)] = join(self.seed.get((pou, path)), v)
            if isinstance(d, float) and d != 0:
                self.facc[(pou, path)] = d if self.facc.get((pou, path), d) == d else None
            parts = sk.split(".")
            for i in range(len(parts)):
                s = ".".join(parts[i:])
                self.suffix[s] = join(self.suffix.get(s), v)

    # ---- environment
    def val(self, pou, path):
        leaf = path.split(".")[-1]
        if "." not in path and leaf in self.globals and leaf not in self.decl.get(pou, {}):
            path = self.it.global_alias[leaf] + leaf
            pou = self.uut
        s = self.seed.get((pou, path))
        if s is None:
            s = self.suffix.get(path, CONST)
        return join(s, self.K.get((pou, path)))

    def _key(self, pou, path):
        leaf = path.split(".")[-1]
        if "." not in path and leaf in self.globals and leaf not in self.decl.get(pou, {}):
            return self.uut, self.it.global_alias[leaf] + leaf
        return pou, path

    def _facc_assign(self, pou, key, e, kd):
        """Assignment to a float accumulator: accumulation by a run-constant (not in a loop,
        once per cycle) or a copy of a float moving at the same rate."""
        q = self.facc[key]
        if e[0] == "ref":
            if kd != ("a", q):
                self.reasons.append(f"{pou}: REAL {key[1]} copied from a different rate")
            return
        ok = False
        if e[0] == "bin" and e[1] in ("+", "-"):
            for x, y in ((e[2], e[3]), (e[3], e[2])):
                if x[0] == "ref" and (y is e[3] or e[1] == "+"):
                    c2, p2, idxbad, bit, fbf = self.ref_path(pou, x[1])
                    if not idxbad and fbf is None and self._key(c2, p2) == key \
                            and self.kind(y, pou) == CONST:
                        ok = True
        if ok and not self.loop:
            self.nacc[key] = self.nacc.get(key, 0) + 1
        else:
            self.reasons.append(f"{pou}: REAL {key[1]} is not a plain accumulator")

    def assign(self, pou, path, kind):
        pou, path = self._key(pou, path)
        key = (pou, path)
        if STRICT_STORES and key in self.seed:
            # a stored integer that moves during the run must be written with exactly its
            # observed rate: otherwise its in-between increments are unknown, and an
            # accumulator reading it (acc := acc + y) is extrapolated wrongly even though
            # the probe at the end sees the original increments again
            self.stores.setdefault(key, set()).add(kind)
        if self.facc and any(k[0] == pou and k[1].startswith(path + ".") for k in self.facc):
            self.reasons.append(f"{pou}: REAL accumulator inside {path} written by a struct copy")
        old = self.K.get(key)
        new = join(old, kind)
        if new != old:
            n = self.changes.get(key, 0) + 1
            self.changes[key] = n
            if n > 6 and _is_aff(new):      # widening of exact rates
                new = _from_dirs([_dir(new)])
            self.K[key] = new
            self.changed = True

    def vtype(self, pou, name):
        d = self.decl.get(pou, {}).get(name)
        if d is None:
            return None
        t = self.it.base_type(d.type) if hasattr(self.it, "base_type") else d.type
        return t

    # ---- references
    def ref_path(self, pou, lv, rd=True):
        """Returns (pou', path, kind-of-indices, fbfield) for an lvalue."""
        names, idxbad = [], False
        bit = False
        for p in lv:
            if isinstance(p, str):
                names.append(p)
            elif isinstance(p, tuple) and p[0] == "bit":
                bit = True
            elif isinstance(p, tuple):
                k = self.kind(p[1], pou)
                if k != CONST:
                    idxbad = True
        # descend into user FB instances / builtin FB fields
        cur = pou
        i = 0
        while i < len(names) - 1:
            t = self.vtype(cur, names[i])
            if t in self.lib and self.lib[t].kind != "FUNCTION":
                cur = t
                i += 1
                continue
            if t in FB_TYPES:
                return cur, ".".join(names[i:]), idxbad, bit, names[-1]
            break
        return cur, ".".join(names[i:]), idxbad, bit, None

    def kind_ref(self, pou, lv):
        if isinstance(lv, tuple) and len(lv) == 2 and all(isinstance(x, str) for x in lv) \
                and self.it.tt.enum_value(lv[0], lv[1]) is not None:
            return CONST
        cur, path, idxbad, bit, fbfield = self.ref_path(pou, lv)
        if idxbad:
            return "bad"
        if fbfield is not None:
            s = self.seed.get((cur, path))
            if s is not None:
                return _from_dirs([_dir(s)]) if fbfield in ("ET",) else s
            if fbfield == "ET" and not self.fb_in_delta:
                return "up"
            return CONST
        v = self.val(cur, path)
        if bit and v != CONST:
            return "bad"
        return v

    # ---- expressions
    def kind(self, e, pou):
        k = e[0]
        if k == "num":
            return CONST
        if k == "ref":
            return self.kind_ref(pou, e[1])
        if k == "not":
            a = self.kind(e[1], pou)
            if _numeric_strict(a):
                return "bad"
            return _not(a)
        if k == "neg":
            a = self.kind(e[1], pou)
            return _scale(a, -1) if _numeric(a) else "bad"
        if k == "bin":
            op = e[1]
            a, b = self.kind(e[2], pou), self.kind(e[3], pou)
            if a == "bad" or b == "bad":
                return "bad"
            if a == CONST and b == CONST:
                return CONST
            if op == "+":
                return _add(a, b)
            if op == "-":
                return _add(a, _scale(b, -1)) if _numeric(b) else "bad"
            if op == "*":
                for x, y, lit in ((a, b, e[2]), (b, a, e[3])):
                    if x == CONST and _numeric(y):
                        if lit[0] == "num" and isinstance(lit[1], (int, float)) \
                                and not isinstance(lit[1], bool):
                            return _scale(y, lit[1])
                        return "mono"         # constant of unknown sign times a moving value
                return "bad"
            if op == "/":
                if b == CONST and _numeric(a):
                    lit = e[3]
                    if lit[0] == "num" and isinstance(lit[1], (int, float)) and lit[1]:
                        if _is_aff(a) and (isinstance(lit[1], float) or a[1] % lit[1] == 0):
                            return ("a", a[1] / lit[1] if isinstance(lit[1], float) else a[1] // lit[1])
                        return _from_dirs([_dir(_scale(a, 1 if lit[1] > 0 else -1))])
                    return "mono"
                return "bad"
            if op in ("<", ">", "<=", ">=", "=", "<>"):
                if not (_numeric(a) and _numeric(b)):
                    # boolean (in)equality
                    return CONST if a == CONST and b == CONST else "bad"
                return _cmp(_add(a, _scale(b, -1)), op)
            if op == "AND":
                return _and(a, b)
            if op == "OR":
                return _or(a, b)
            return "bad"                      # MOD, XOR, **, shifts ...
        if k == "call":
            f = e[1]
            if f in CLOCK_FUNCS:
                return ("a", self.clock_rate * (1000 if f == "T_PLC_US" else 1))
            args = [a for a in e[2] if a[0] != "out"]
            ks = [self.kind(a[-1], pou) for a in args]
            if f in self.lib and self.lib[f].kind == "FUNCTION":
                self.sites[(pou, f)] = self.sites.get((pou, f), 0) + 2   # may run repeatedly
                self._bind(f, args, ks)
                return self.val(f, f)
            if all(x == CONST for x in ks):
                return CONST
            if any(x == "bad" for x in ks):
                return "bad"
            if f == "MOVE" and len(ks) == 1:
                return ks[0]
            if "_TO_" in f and len(ks) == 1:
                src = f.split("_TO_")[0]
                x = ks[0]
                if _numeric_strict(x) and src in NARROW_INTS and args[0][-1][0] != "ref":
                    return "bad"   # the argument is truncated to `src` and may wrap mid-run
                if not _numeric(x):
                    if src == "BOOL" and x in ("inc", "dec", "bmono"):
                        return {"inc": "up", "dec": "down", "bmono": "mono"}[x]
                    return "bad"
                if f.endswith("_TO_BOOL"):
                    return "bad"
                if "REAL" in src and _is_aff(x):
                    return _from_dirs([_dir(x)])
                return x
            if f in ("MIN", "MAX", "LIMIT"):
                if all(_numeric(x) for x in ks):
                    return _from_dirs([_dir(x) for x in ks])
                return "bad"
            if f in MONO_FUNCS and len(ks) == 1 and _numeric(ks[0]):
                return _from_dirs([_dir(ks[0])])
            if f in ("SEL", "MUX") and ks[0] == CONST:
                r = None
                for x in ks[1:]:
                    r = join(r, x)
                return r
            return "bad"
        return "bad"

    def _bind(self, typ, args, ks):
        ins = [d for d in self.lib[typ].vars if d.kind in ("VAR_INPUT", "VAR_IN_OUT")]
        pos = 0
        for a, kd in zip(args, ks):
            if a[0] == "in":
                self.assign(typ, a[1], kd)
            elif a[0] == "pos":
                if pos < len(ins):
                    self.assign(typ, ins[pos].name, kd)
                pos += 1

    # ---- statements
    def cond(self, c, pou, what):
        k = self.kind(c, pou)
        if k not in (CONST, "inc", "dec", "bmono"):
            self.reasons.append(f"{pou}: {what} {k}")

    def _outs(self, bid):
        if self.taken is None:
            return {True, False}
        return self.taken.get(bid)

    def _arms(self, arms, els, pou, case=False):
        """IF / CASE arms; with a known run path, arms never evaluated (or never taken) are
        skipped: the path is the same at every step of the run."""
        for bid, c, b in arms:
            outs = self._outs(bid)
            if outs is None:
                return                        # this arm (and everything after) unreached
            if not case:
                self.cond(c, pou, "IF")
            if True in outs:
                self.stmts(b, pou)
            if False not in outs:
                return
        self.stmts(els, pou)

    def stmts(self, body, pou):
        for s in body or []:
            t = s[0]
            if t == "assign":
                kd = self.kind(s[2], pou)
                cur, path, idxbad, bit, fbf = self.ref_path(pou, s[1])
                if idxbad and kd is not None:
                    self.reasons.append(f"{pou}: store through moving index {path}")
                if bit and kd != CONST:
                    kd = "bad"
                if self.facc and self._key(cur, path) in self.facc:
                    self._facc_assign(pou, self._key(cur, path), s[2], kd)
                self.assign(cur, path, kd)
            elif t == "if":
                self._arms(s[1], s[2], pou)
            elif t == "case":
                if s[2] and self._outs(s[2][0][0]) is None:
                    continue
                if self.kind(s[1], pou) != CONST:
                    self.reasons.append(f"{pou}: CASE on moving selector")
                self._arms(s[2], s[3], pou, case=True)
            elif t == "for":
                ks = [self.kind(x, pou) for x in s[2:5] if x is not None]
                lk = CONST if all(x == CONST for x in ks) else "bad"
                if any(not _numeric(x) or x == "bad" for x in ks):
                    self.reasons.append(f"{pou}: FOR bounds")
                self.assign(pou, s[1], lk)
                self.loop += 1
                self.stmts(s[5], pou)
                self.loop -= 1
            elif t == "while":
                if self._outs(s[1]) is None:
                    continue
                self.cond(s[2], pou, "WHILE")
                self.loop += 1
                self.stmts(s[3], pou)
                self.loop -= 1
            elif t == "repeat":
                if self._outs(s[1]) is None:
                    continue
                self.loop += 1
                self.stmts(s[2], pou)
                self.loop -= 1
                self.cond(s[3], pou, "REPEAT")
            elif t == "call":
                self.call(s, pou)

    def call(self, s, pou):
        lv, args = s[1], s[2]
        cur, path, idxbad, bit, _ = self.ref_path(pou, lv)
        if idxbad:
            self.reasons.append(f"{pou}: call through moving index")
        t = self.vtype(cur, path) if "." not in path else None
        if t is None and len(lv) == 1 and isinstance(lv[0], str):
            t = self.vtype(pou, lv[0])
        ins = [a for a in args if a[0] != "out"]
        ks = [self.kind(a[-1], pou) for a in ins]
        if t in self.lib:
            self.sites[(pou, t)] = self.sites.get((pou, t), 0) + (2 if self.loop else 1)
            self._bind(t, ins, ks)
            decl = self.decl[t]
            for a in ins:                     # VAR_IN_OUT copy-back
                if a[0] == "in" and a[1] in decl and decl[a[1]].kind == "VAR_IN_OUT" \
                        and a[2][0] == "ref":
                    c2, p2, *_ = self.ref_path(pou, a[2][1])
                    self.assign(c2, p2, self.val(t, a[1]))
            for a in args:
                if a[0] == "out":
                    c2, p2, *_ = self.ref_path(pou, a[2])
                    self.assign(c2, p2, self.val(t, a[1]))
        else:
            for kd in ks:
                if kd not in (CONST, "inc", "dec", "bmono"):
                    self.reasons.append(f"{pou}: FB {path} input {kd}")
            for a in args:
                if a[0] == "out":
                    c2, p2, *_ = self.ref_path(pou, a[2])
                    self.assign(c2, p2, "up" if a[1] == "ET" and not self.fb_in_delta
                                else self.seed.get((cur, f"{path}.{a[1]}"), CONST))

    def run(self):
        self.changes = {}
        for _ in range(40):
            self.changed = False
            self.reasons = []
            self.nacc, self.sites, self.stores = {}, {}, {}
            for p in self.lib.values():
                self.stmts(p.body, p.name)
            if not self.changed:
                break
        else:
            self.reasons.append("no fixpoint")
        if self.facc:
            self._facc_final()
        for key, kinds in self.stores.items():
            seed = self.seed[key]
            for kd in kinds:
                if not (_is_aff(kd) and (kd == seed or not _is_aff(seed))):
                    self.reasons.append(f"{key[0]}: store to {key[1]} is {kd}, not affine "
                                        f"at the run's rate")
                    break
        return not self.reasons, sorted(set(self.reasons))

    def _mult(self, pou, seen=()):
        """How often the body of `pou` runs per cycle (2 = more than once)."""
        if pou == self.uut:
            return 1
        if pou in seen:
            return 2
        n = 0
        for (caller, callee), c in self.sites.items():
            if callee == pou:
                n += c * self._mult(caller, seen + (pou,))
        return n

    def _facc_final(self):
        for key, q in self.facc.items():
            pou, path = key
            if q is None or self.val(pou, path) != ("a", q):
                self.reasons.append(f"{pou}: REAL {path} does not keep its rate")
            elif self.nacc.get(key, 0) > 1 or (self.nacc.get(key) and self._mult(pou) > 1):
                self.reasons.append(f"{pou}: REAL {path} accumulated more than once per cycle")


def check_run(it, deltas, clock_rate, fb_in_delta=False, path=None):
    return RateAnalysis(it, deltas, clock_rate, fb_in_delta, path).run()
