"""First-order mutants of an ST POU, for measuring the fault-detection power of test suites.

Operators (classic + PLC-relevant):
  ROR  relational operator replacement      (<  -> <=, >, ...)
  LCR  logical connector replacement        (AND <-> OR)
  AOR  arithmetic operator replacement      (+ <-> -, * <-> /)
  NEG  branch condition negation            (IF c -> IF NOT c)
  CRP  constant replacement                 (n -> n+1 / n-1; durations n -> n/2, 2n; TRUE<->FALSE)
  SDL  assignment deletion
Applied to the *subject* POU only (the program, or the FB wrapped by an APP_ harness).
"""
from __future__ import annotations

import dataclasses
import random

ROR = {"<": ["<=", ">"], "<=": ["<", ">="], ">": [">=", "<"], ">=": [">", "<="],
       "=": ["<>"], "<>": ["="]}
AOR = {"+": ["-"], "-": ["+"], "*": ["/"], "/": ["*"]}
LCR = {"AND": ["OR"], "OR": ["AND"]}


def _expr_mutants(e):
    k = e[0]
    if k == "num":
        v = e[1]
        if isinstance(v, bool):
            yield ("CRP", ("num", not v))
        elif isinstance(v, int):
            if abs(v) >= 1000:   # durations / large constants
                yield ("CRP", ("num", v // 2))
                yield ("CRP", ("num", v * 2))
            else:
                yield ("CRP", ("num", v + 1))
                yield ("CRP", ("num", v - 1))
        elif isinstance(v, float):
            yield ("CRP", ("num", v * 1.1 + 0.1))
    elif k == "bin":
        op = e[1]
        for table, name in ((ROR, "ROR"), (AOR, "AOR"), (LCR, "LCR")):
            for op2 in table.get(op, []):
                yield (name, ("bin", op2, e[2], e[3]))
        for d, a in _expr_mutants(e[2]):
            yield (d, ("bin", op, a, e[3]))
        for d, b in _expr_mutants(e[3]):
            yield (d, ("bin", op, e[2], b))
    elif k in ("not", "neg"):
        for d, a in _expr_mutants(e[1]):
            yield (d, (k, a))
    elif k == "call":
        for i, a in enumerate(e[2]):
            if a[0] == "out":
                continue
            for d, x in _expr_mutants(a[-1]):
                args = list(e[2])
                args[i] = a[:-1] + (x,)
                yield (d, ("call", e[1], args))


def _stmt_mutants(s):
    k = s[0]
    if k == "assign":
        yield ("SDL", None)
        for d, e in _expr_mutants(s[2]):
            yield (d, ("assign", s[1], e))
    elif k == "call":
        for i, a in enumerate(s[2]):
            if a[0] == "out":
                continue
            for d, x in _expr_mutants(a[-1]):
                args = list(s[2])
                args[i] = a[:-1] + (x,)
                yield (d, ("call", s[1], args))
    elif k == "if":
        arms = s[1]
        for i, (bid, c, body) in enumerate(arms):
            yield ("NEG", ("if", arms[:i] + [(bid, ("not", c), body)] + arms[i + 1:], s[2]))
            for d, c2 in _expr_mutants(c):
                yield (d, ("if", arms[:i] + [(bid, c2, body)] + arms[i + 1:], s[2]))
            for d, b2 in _block_mutants(body):
                yield (d, ("if", arms[:i] + [(bid, c, b2)] + arms[i + 1:], s[2]))
        if s[2]:
            for d, b2 in _block_mutants(s[2]):
                yield (d, ("if", arms, b2))
    elif k == "case":
        arms = s[2]
        for i, (bid, labels, body) in enumerate(arms):
            for d, b2 in _block_mutants(body):
                yield (d, ("case", s[1], arms[:i] + [(bid, labels, b2)] + arms[i + 1:], s[3]))
        if s[3]:
            for d, b2 in _block_mutants(s[3]):
                yield (d, ("case", s[1], arms, b2))
    elif k == "while":
        for d, b2 in _block_mutants(s[3]):
            yield (d, ("while", s[1], s[2], b2))
    elif k == "for":
        for d, b2 in _block_mutants(s[5]):
            yield (d, s[:5] + (b2,))


def _block_mutants(stmts):
    for i, s in enumerate(stmts):
        for d, s2 in _stmt_mutants(s):
            new = list(stmts)
            if s2 is None:
                del new[i]
            else:
                new[i] = s2
            yield (d, new)


def subject_of(prog):
    if prog.name.startswith("APP_") and prog.name[4:] in prog.library:
        return prog.library[prog.name[4:]]
    return prog


def mutants(prog, limit=40, seed=0):
    """Returns a list of (operator, mutated_program)."""
    subj = subject_of(prog)
    allm = list(_block_mutants(subj.body))
    rnd = random.Random(seed)
    if len(allm) > limit:
        allm = rnd.sample(allm, limit)
    out = []
    for d, body in allm:
        lib = {n: dataclasses.replace(p) for n, p in prog.library.items()}
        lib[subj.name] = dataclasses.replace(subj, body=body)
        for p in lib.values():
            p.library = lib
        out.append((d, lib[prog.name]))
    return out
