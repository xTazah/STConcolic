"""Static check guarding concrete fast-forward.

Fast-forward skips the cycles of a stutter run by probing only the last one. That is exact
only if every branch decision, restricted to the run, is *convex* in elapsed time (the set
of cycles on which it holds is an interval). Within a run, time-dependent numbers evolve
affinely (clock, counters, ET copies) or min-saturated (timer ET); inputs are constant.

Abstract domain per expression (flow-insensitive, inter-procedural over user FBs):
    None   not time-dependent
    'num'  time-dependent number, monotone in elapsed time
    'mono' boolean that is a monotone function of time (threshold), closed under NOT
    'conv' boolean whose truth set is an interval (e.g. '=' or a conjunction). Its *false*
           set is not convex, so a stutter run that observes it FALSE could jump over the
           point where it holds: 'conv' branch conditions are therefore rejected as well
    'bad'  possibly non-convex (MOD, '<>', OR of two time predicates, NOT of an interval,
           bit ops, products of two time values, trig, CASE on a time selector, passing
           time values to a user FUNCTION, ...)
Variables that change affinely within a run without a data dependence on time (counters
`cnt := cnt + 1` incremented every cycle) are passed in as `extra` (leaf names whose
per-cycle delta is non-zero in the run being accelerated) and seeded as 'num'.
Any branch condition of kind 'bad' or 'conv' disables fast-forward for the program. Conservative:
false alarms only cost speed (symbolic compression is unaffected).
"""
from __future__ import annotations

from .interp import CLOCK_FUNCS

_ORDER = {None: 0, "mono": 1, "conv": 2, "num": 2, "bad": 3}
MONO_CALLS = {"MIN", "MAX", "LIMIT", "TRUNC", "MOVE"}


def _join(a, b):
    if a is None:
        return b
    if b is None or a == b:
        return a
    if {a, b} <= {"mono", "conv"}:
        return "conv"
    return "bad"


def _stmts(body):
    for s in body or []:
        yield s
        if s[0] == "if":
            for _, _, b in s[1]:
                yield from _stmts(b)
            yield from _stmts(s[2])
        elif s[0] == "case":
            for _, _, b in s[2]:
                yield from _stmts(b)
            yield from _stmts(s[3])
        elif s[0] == "for":
            yield from _stmts(s[5])
        elif s[0] == "while":
            yield from _stmts(s[3])
        elif s[0] == "repeat":
            yield from _stmts(s[2])


class _Analysis:
    def __init__(self, prog, extra=()):
        self.lib = prog.library or {prog.name: prog}
        self.K = {}           # (pou, var) -> kind
        self.extra = set(extra)
        for p in self.lib.values():
            for d in p.vars:
                if d.name in self.extra:
                    self.K[(p.name, d.name)] = "num"
        self.types = {p.name: {d.name: d.type for d in p.vars} for p in self.lib.values()}

    def var(self, pou, name):
        return self.K.get((pou.name, name))

    def kind(self, e, pou):
        k = e[0]
        if k == "num":
            return None
        if k == "ref":
            lv = e[1]
            if len(lv) >= 2 and lv[-1] == "ET":
                return "num"
            if len(lv) >= 2 and isinstance(lv[-1], str) and lv[-1] in self.extra:
                return "num"
            if any(isinstance(p, tuple) and p[0] == "bit" for p in lv):
                return "bad" if self.var(pou, lv[0]) else None
            if len(lv) >= 2 and isinstance(lv[1], str):   # output of a user FB instance
                typ = self.types[pou.name].get(lv[0])
                if typ in self.lib:
                    return self.K.get((typ, lv[1]))
                return None
            return self.var(pou, lv[0])
        if k == "not":
            a = self.kind(e[1], pou)
            return {None: None, "mono": "mono"}.get(a, "bad")
        if k == "neg":
            a = self.kind(e[1], pou)
            return a if a in (None, "num") else "bad"
        if k == "bin":
            op = e[1]
            a, b = self.kind(e[2], pou), self.kind(e[3], pou)
            if a == "bad" or b == "bad":
                return "bad"
            if a is None and b is None:
                return None
            if op in ("+", "-"):
                return "num" if {a, b} <= {None, "num"} else "bad"
            if op == "*":
                return "num" if (a is None or b is None) and "num" in (a, b) else "bad"
            if op == "/":
                return "num" if b is None and a == "num" else "bad"
            if op in ("MOD", "**", "<>"):
                return "bad"
            if op in ("<", ">", "<=", ">="):
                return "mono" if {a, b} <= {None, "num"} else "bad"
            if op == "=":
                return "conv" if {a, b} <= {None, "num"} else "bad"
            if op == "AND":
                if "num" in (a, b):
                    return "bad"          # bitwise
                if a is None or b is None:
                    return a or b
                return "conv"
            if op == "OR":
                if "num" in (a, b):
                    return "bad"
                if a is None or b is None:
                    return a or b
                return "bad"
            return "bad"                  # XOR and anything else
        if k == "call":
            f = e[1]
            if f in CLOCK_FUNCS:
                return "num"
            ks = [self.kind(a[-1], pou) for a in e[2] if a[0] != "out"]
            if all(x is None for x in ks):
                return None
            if f in MONO_CALLS or "_TO_" in f:
                return "num" if all(x in (None, "num") for x in ks) else (
                    ks[0] if "_TO_" in f and len(ks) == 1 else "bad")
            return "bad"
        return "bad"

    def run(self):
        changed = True
        it = 0
        while changed and it < 50:
            changed = False
            it += 1
            for pou in self.lib.values():
                for s in _stmts(pou.body):
                    upd = []
                    if s[0] == "assign":
                        upd.append(((pou.name, s[1][0]), self.kind(s[2], pou)))
                    elif s[0] == "call":
                        typ = self.types[pou.name].get(s[1][0])
                        if typ in self.lib and len(s[1]) == 1:
                            for a in s[2]:
                                if a[0] == "in":
                                    upd.append(((typ, a[1]), self.kind(a[2], pou)))
                        for a in s[2]:
                            if a[0] == "out":
                                upd.append(((pou.name, a[2][0]), "num"))
                    elif s[0] == "for":
                        upd.append(((pou.name, s[1]), None))
                    for key, k in upd:
                        if k is None:
                            continue
                        old = self.K.get(key)
                        new = _join(old, k)
                        if new != old:
                            self.K[key] = new
                            changed = True
        reasons = []
        for pou in self.lib.values():
            for s in _stmts(pou.body):
                conds = []
                if s[0] == "if":
                    conds = [c for _, c, _ in s[1]]
                elif s[0] == "while":
                    conds = [s[2]]
                elif s[0] == "repeat":
                    conds = [s[3]]
                elif s[0] == "case" and self.kind(s[1], pou) is not None:
                    reasons.append(f"{pou.name}: CASE on a time-dependent selector")
                for c in conds:
                    kc = self.kind(c, pou)
                    if kc == "bad":
                        reasons.append(f"{pou.name}: possibly non-convex time condition {_show(c)}")
                    elif kc == "conv":
                        reasons.append(f"{pou.name}: interval condition (false side non-convex) {_show(c)}")
        return (not reasons), sorted(set(reasons))


def _show(e, depth=0):
    if depth > 3:
        return "…"
    k = e[0]
    if k == "num":
        return str(e[1])
    if k == "ref":
        return ".".join(p if isinstance(p, str) else "[]" for p in e[1])
    if k == "bin":
        return f"({_show(e[2], depth + 1)} {e[1]} {_show(e[3], depth + 1)})"
    if k in ("not", "neg"):
        return f"{k.upper()} {_show(e[1], depth + 1)}"
    if k == "call":
        return f"{e[1]}(…)"
    return k


def check(prog, extra=()):
    """Returns (fast_forward_safe: bool, reasons: list[str]). `extra`: variable names that
    additionally evolve affinely in the run (seeded as time-dependent numbers)."""
    return _Analysis(prog, extra).run()
