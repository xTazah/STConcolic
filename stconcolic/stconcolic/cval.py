"""Concolic values: pairs (concrete, symbolic) where symbolic is a z3 expr or None.

None means "this value does not depend on any symbolic input", which keeps pure concrete
execution fast (no z3 objects are created at all).
"""
import z3


def C(c):
    return (c, None)


def lift(v):
    c, s = v
    if s is not None:
        return s
    if isinstance(c, bool):
        return z3.BoolVal(c)
    return z3.IntVal(c)


def _both_none(*vs):
    for v in vs:
        if v[1] is not None:
            return False
    return True


def _trunc_div(a, b):
    if b == 0:
        return 0  # runtime error in a real PLC; treated as 0 here (flagged elsewhere)
    q = abs(a) // abs(b)
    return q if (a >= 0) == (b >= 0) else -q


def _trunc_mod(a, b):
    if b == 0:
        return 0
    return a - b * _trunc_div(a, b)


def _z3_trunc_div(a, b):
    q = z3.If(a >= 0, a / b, -((-a) / b))  # correct for b > 0 (the common case)
    return z3.If(b == 0, 0, z3.If(b > 0, q, -q))


_PY = {
    "AND": lambda a, b: a and b if isinstance(a, bool) else a & b,
    "OR": lambda a, b: a or b if isinstance(a, bool) else a | b,
    "XOR": lambda a, b: a != b if isinstance(a, bool) else a ^ b,
    "=": lambda a, b: a == b,
    "<>": lambda a, b: a != b,
    "<": lambda a, b: a < b,
    ">": lambda a, b: a > b,
    "<=": lambda a, b: a <= b,
    ">=": lambda a, b: a >= b,
    "+": lambda a, b: a + b,
    "-": lambda a, b: a - b,
    "*": lambda a, b: a * b,
    "/": _trunc_div,
    "MOD": _trunc_mod,
}

_Z3 = {
    "AND": lambda a, b: z3.And(a, b),
    "OR": lambda a, b: z3.Or(a, b),
    "XOR": lambda a, b: z3.Xor(a, b),
    "=": lambda a, b: a == b,
    "<>": lambda a, b: a != b,
    "<": lambda a, b: a < b,
    ">": lambda a, b: a > b,
    "<=": lambda a, b: a <= b,
    ">=": lambda a, b: a >= b,
    "+": lambda a, b: a + b,
    "-": lambda a, b: a - b,
    "*": lambda a, b: a * b,
    "/": _z3_trunc_div,
    "MOD": lambda a, b: a - b * _z3_trunc_div(a, b),
}


def binop(op, a, b):
    c = _PY[op](a[0], b[0])
    if a[1] is None and b[1] is None:
        return (c, None)
    # constant folding for boolean connectives with one concrete operand (keeps terms small)
    if isinstance(c, bool) and op in ("AND", "OR"):
        for x, y in ((a, b), (b, a)):
            if x[1] is None:
                if op == "AND":
                    return (False, None) if not x[0] else y
                return (True, None) if x[0] else y
    return (c, _Z3[op](lift(a), lift(b)))


def NOT(a):
    return (not a[0], None if a[1] is None else z3.Not(a[1]))


def NEG(a):
    return (-a[0], None if a[1] is None else -a[1])


def AND(a, b):
    return binop("AND", a, b)


def OR(a, b):
    return binop("OR", a, b)


def ADD(a, b):
    return binop("+", a, b)


def MUL(a, b):
    return binop("*", a, b)


def GE(a, b):
    return binop(">=", a, b)


def LT(a, b):
    return binop("<", a, b)


def ITE(c, a, b):
    cc = a[0] if c[0] else b[0]
    if _both_none(c, a, b):
        return (cc, None)
    if c[1] is None:  # condition is concrete: no need for an If
        return a if c[0] else b
    return (cc, z3.If(c[1], lift(a), lift(b)))


def MIN(a, b):
    return ITE(binop("<=", a, b), a, b)


def MAX(a, b):
    return ITE(binop(">=", a, b), a, b)
