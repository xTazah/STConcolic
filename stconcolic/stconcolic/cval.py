"""Concolic values: pairs (concrete, symbolic) where symbolic is a z3 expr or None.

None means "this value does not depend on any symbolic input", which keeps pure concrete
execution fast (no z3 objects are created at all). Operations z3 cannot express well
(bitwise ops on integers, shifts, transcendental functions) are *concretized*: the result
keeps its concrete value and drops the symbolic part (sound for concolic testing, only
incomplete).
"""
import math

import z3


def C(c):
    return (c, None)


def lift(v):
    c, s = v
    if s is not None:
        return s
    if isinstance(c, bool):
        return z3.BoolVal(c)
    if isinstance(c, float):
        return z3.RealVal(c)
    return z3.IntVal(c)


def _both_none(*vs):
    for v in vs:
        if v[1] is not None:
            return False
    return True


def _trunc_div(a, b):
    if isinstance(a, float) or isinstance(b, float):
        return a / b if b != 0 else 0.0
    if b == 0:
        return 0  # runtime error in a real PLC; treated as 0 here
    q = abs(a) // abs(b)
    return q if (a >= 0) == (b >= 0) else -q


def _trunc_mod(a, b):
    if b == 0:
        return 0
    if isinstance(a, float) or isinstance(b, float):
        return math.fmod(a, b)
    return a - b * _trunc_div(a, b)


def _z3_div(a, b):
    if a.is_real() or b.is_real():
        return z3.If(b == 0, z3.RealVal(0), a / b)
    q = z3.If(a >= 0, a / b, -((-a) / b))  # truncation toward zero for b > 0
    return z3.If(b == 0, 0, z3.If(b > 0, q, -q))


def _bitop(op):
    def f(a, b):
        if isinstance(a, bool) and isinstance(b, bool):
            return {"AND": a and b, "OR": a or b, "XOR": a != b}[op]
        a, b = int(a), int(b)
        return {"AND": a & b, "OR": a | b, "XOR": a ^ b}[op]
    return f


_PY = {
    "AND": _bitop("AND"), "OR": _bitop("OR"), "XOR": _bitop("XOR"),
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
    "**": lambda a, b: float(a) ** float(b),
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
    "/": _z3_div,
    "MOD": lambda a, b: a - b * _z3_div(a, b),
}


def _is_bool(v):
    return isinstance(v[0], bool)


def binop(op, a, b):
    # bool/int mixing (e.g. BOOL compared with 0/1): coerce bools to ints
    if op not in ("AND", "OR", "XOR") and _is_bool(a) != _is_bool(b):
        a, b = to_int(a) if _is_bool(a) else a, to_int(b) if _is_bool(b) else b
    if op in ("AND", "OR", "XOR") and _is_bool(a) != _is_bool(b):
        a, b = to_int(a) if _is_bool(a) else a, to_int(b) if _is_bool(b) else b
    c = _PY[op](a[0], b[0])
    if a[1] is None and b[1] is None:
        return (c, None)
    if op in ("AND", "OR", "XOR") and not isinstance(c, bool):
        return (c, _z3_bitwise(op, a, b))
    if op == "**":
        return (c, None)
    # constant folding for boolean connectives with one concrete operand (keeps terms small)
    if isinstance(c, bool) and op in ("AND", "OR"):
        for x, y in ((a, b), (b, a)):
            if x[1] is None:
                if op == "AND":
                    return (False, None) if not x[0] else y
                return (True, None) if x[0] else y
    return (c, _Z3[op](lift(a), lift(b)))


def _z3_bitwise(op, a, b):
    """Bitwise ops on (non-negative) integers. A constant low-bit mask becomes a linear MOD;
    otherwise go through 64-bit bit-vectors (Int2BV / BV2Int)."""
    if op == "AND":
        for x, y in ((a, b), (b, a)):
            if x[1] is None and isinstance(x[0], int) and x[0] > 0 and (x[0] & (x[0] + 1)) == 0:
                return lift(y) % (x[0] + 1)
    try:
        ba, bb = z3.Int2BV(lift(a), 64), z3.Int2BV(lift(b), 64)
    except z3.Z3Exception:
        return None
    r = {"AND": ba & bb, "OR": ba | bb, "XOR": ba ^ bb}[op]
    return z3.BV2Int(r)


def shift(op, a, n):
    """SHL/SHR by a concrete amount: multiplication/division by a power of two."""
    c = a[0] << n if op == "SHL" else a[0] >> n
    if a[1] is None:
        return (c, None)
    return (c, a[1] * (2 ** n) if op == "SHL" else a[1] / (2 ** n))


def to_int(v):
    c, s = v
    if isinstance(c, bool):
        return (int(c), None if s is None else z3.If(s, z3.IntVal(1), z3.IntVal(0)))
    if isinstance(c, float):
        ci = int(c)  # truncation
        if s is None:
            return (ci, None)
        return (ci, z3.If(s >= 0, z3.ToInt(s), -z3.ToInt(-s)))
    return v


def to_real(v):
    c, s = v
    if isinstance(c, bool):
        v = to_int(v)
        c, s = v
    return (float(c), None if s is None else (s if s.is_real() else z3.ToReal(s)))


def to_bool(v):
    c, s = v
    if isinstance(c, bool):
        return v
    return (c != 0, None if s is None else s != 0)


def NOT(a):
    if not isinstance(a[0], bool):
        return (~int(a[0]), None)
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
    if _is_bool(a) != _is_bool(b):
        a, b = to_int(a), to_int(b)
    if isinstance(a[0], float) != isinstance(b[0], float):
        a, b = to_real(a), to_real(b)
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
