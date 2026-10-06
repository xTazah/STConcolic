"""Parse a subset of IEC 61131-3 Structured Text into a small tuple-based AST.

Identifiers are case-insensitive in ST; all names are normalised to UPPER CASE.

AST shapes
----------
POU: dataclass Pou(kind, name, rettype, vars, body)
lvalue: tuple of parts; parts are names (str) or ('idx', expr). e.g. ('T1', 'Q'), ('A', ('idx', e))
Statements:
    ('assign', lval, expr)
    ('call', lval, [args])        args: ('in', NAME, expr) | ('out', NAME, lval) | ('pos', expr)
    ('if', [(bid, cond, body)], else_body | None)
    ('case', sel_expr, [(bid, [labels], body)], else_body | None)
    ('for', var, lo, hi, step|None, body)
    ('while', bid, cond, body)       ('repeat', bid, body, cond)
    ('return',)  ('exit',)
Expressions:
    ('num', int|float|bool) ('ref', lval) ('not', e) ('neg', e) ('bin', op, a, b)
    ('call', fname, [args])
Every IF/ELSIF condition, CASE arm and loop condition gets a unique branch id (bid).
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field

from lark import Lark, Transformer, Token

_GRAMMAR = open(os.path.join(os.path.dirname(__file__), "st.lark")).read()
_PARSER = Lark(_GRAMMAR, parser="lalr", lexer="contextual", propagate_positions=True)


@dataclass
class VarDecl:
    kind: str          # VAR_INPUT, VAR_OUTPUT, VAR_IN_OUT, VAR, VAR_TEMP, ...
    name: str
    type: str          # upper-case base type, e.g. BOOL, INT, TIME, TON, user FB name
    init: object       # expr | ('array', [exprs]) | None
    dims: tuple | None = None   # (lo, hi) for 1-D arrays
    constant: bool = False


@dataclass
class Pou:
    kind: str          # PROGRAM | FUNCTION_BLOCK | FUNCTION
    name: str
    rettype: str | None
    vars: list
    body: list
    branch_lines: dict = field(default_factory=dict)  # bid -> source line
    regions: dict = field(default_factory=dict)
    library: dict = field(default_factory=dict)       # name -> Pou (all POUs of the file)

    @property
    def n_branch_outcomes(self):
        return 2 * len(self.branch_lines)

    def inputs(self):
        return [v for v in self.vars if v.kind in ("VAR_INPUT", "VAR_IN_OUT")]

    def outputs(self):
        return [v for v in self.vars if v.kind in ("VAR_OUTPUT", "VAR_IN_OUT")]


Program = Pou  # backwards-compatible name

_TIME_RE = re.compile(r"(\d+(?:\.\d+)?)(ms|us|ns|d|h|m|s)", re.I)
_UNIT_MS = {"d": 86_400_000, "h": 3_600_000, "m": 60_000, "s": 1000, "ms": 1, "us": 0.001, "ns": 1e-6}


def parse_time_literal(text: str) -> int:
    """T#1m30s500ms -> milliseconds."""
    body = text.split("#", 1)[1].replace("_", "")
    neg = body.startswith("-")
    body = body.lstrip("-")
    total, pos = 0.0, 0
    for m in _TIME_RE.finditer(body):
        if m.start() != pos:
            raise ValueError(f"bad time literal {text}")
        total += float(m.group(1)) * _UNIT_MS[m.group(2).lower()]
        pos = m.end()
    if pos != len(body):
        try:  # T#500 (plain number) is ms in some dialects
            total = float(body)
        except ValueError:
            raise ValueError(f"bad time literal {text}")
    v = int(round(total))
    return -v if neg else v


def _parse_int(text):
    return int(text.replace("_", ""))


def _parse_typed(text):
    typ, val = text.split("#", 1)
    typ = typ.upper()
    val = val.replace("_", "")
    if typ in ("BOOL",):
        return val.upper() in ("TRUE", "1")
    if typ in ("REAL", "LREAL"):
        return float(val)
    if "#" in val:  # DWORD#16#FF
        base, digits = val.split("#", 1)
        return int(digits, int(base))
    if re.fullmatch(r"-?\d+", val):
        return int(val)
    if val.upper() in ("TRUE", "FALSE"):
        return val.upper() == "TRUE"
    return float(val)


class _ToAst(Transformer):
    def __init__(self):
        super().__init__()
        self.bid = 0
        self.lines = {}

    def _new_bid(self, line):
        b = self.bid
        self.bid += 1
        self.lines[b] = line
        return b

    def NAME(self, tok):
        return Token("NAME", str(tok).upper(), tok.start_pos, tok.line, tok.column)

    # ---- declarations
    def sint_pos(self, ch):
        return _parse_int(ch[0])

    def sint_neg(self, ch):
        return -_parse_int(ch[0])

    def t_simple(self, ch):
        return (str(ch[0]), None)

    def t_array(self, ch):
        nums = [c for c in ch if isinstance(c, int)]
        return (str(ch[-1]), (nums[0], nums[1]))

    def t_string(self, ch):
        return (str(ch[0]), None)

    def array_init(self, ch):
        return ("array", list(ch))

    def var_decl(self, ch):
        names = [str(c) for c in ch if isinstance(c, Token) and c.type == "NAME"]
        typ = next(c for c in ch if isinstance(c, tuple) and len(c) == 2 and (c[1] is None or isinstance(c[1], tuple)))
        idx = ch.index(typ)
        init = ch[idx + 1] if idx + 1 < len(ch) else None
        return [(n, typ[0], typ[1], init) for n in names]

    def var_block(self, ch):
        kind = str(ch[0]).upper()
        const = any(isinstance(c, Token) and c.type == "VAR_QUAL" and str(c).upper() == "CONSTANT" for c in ch)
        out = []
        for decls in ch[1:]:
            if isinstance(decls, list):
                out += [VarDecl(kind, n, t, i, d, const) for (n, t, d, i) in decls]
        return out

    def pou(self, ch):
        kind = str(ch[0]).upper()
        name = str(ch[1])
        rettype = None
        vars_, body = [], []
        for c in ch[2:]:
            if isinstance(c, tuple) and len(c) == 2 and c[0] != "stmts" and (c[1] is None or isinstance(c[1], tuple)):
                rettype = c[0]
            elif isinstance(c, list) and c and isinstance(c[0], VarDecl):
                vars_ += c
            elif isinstance(c, tuple) and c[0] == "stmts":
                body = c[1]
        lines = dict(self.lines)
        self.lines = {}
        return Pou(kind, name, rettype, vars_, body, lines)

    def start(self, ch):
        return ch

    # ---- statements
    def stmt_list(self, ch):
        return ("stmts", [s for s in ch if s is not None])

    def empty(self, _):
        return None

    def sel_field(self, ch):
        return str(ch[0])

    def sel_bit(self, ch):
        return ("bit", int(ch[0]))

    def sel_index(self, ch):
        return ("idx", ch[0])

    def lvalue(self, ch):
        return tuple(str(c) if isinstance(c, Token) else c for c in ch)

    def assign(self, ch):
        return ("assign", ch[0], ch[1])

    def arg_in(self, ch):
        return ("in", str(ch[0]), ch[1])

    def arg_out(self, ch):
        return ("out", str(ch[0]), ch[1])

    def arg_pos(self, ch):
        return ("pos", ch[0])

    def callstmt(self, ch):
        return ("call", ch[0], [a for a in ch[1:] if a is not None])

    def elsif(self, ch):
        return ("elsif", ch[1], ch[3][1], ch[0].line)

    def else_part(self, ch):
        return ("else", ch[1][1])

    def if_stmt(self, ch):
        arms = [(self._new_bid(ch[0].line), ch[1], ch[3][1])]
        els = None
        for c in ch[4:]:
            if isinstance(c, tuple) and c[0] == "elsif":
                arms.append((self._new_bid(c[3]), c[1], c[2]))
            elif isinstance(c, tuple) and c[0] == "else":
                els = c[1]
        return ("if", arms, els)

    def label_single(self, ch):
        return ("one", ch[0])

    def label_range(self, ch):
        return ("range", ch[0], ch[1])

    def case_arm(self, ch):
        return ("arm", ch[:-1], ch[-1][1])

    def case_stmt(self, ch):
        sel = ch[1]
        arms, els = [], None
        for c in ch[3:]:
            if isinstance(c, tuple) and c[0] == "arm":
                arms.append((self._new_bid(ch[0].line), c[1], c[2]))
            elif isinstance(c, tuple) and c[0] == "else":
                els = c[1]
        return ("case", sel, arms, els)

    def for_stmt(self, ch):
        items = [c for c in ch if not (isinstance(c, Token) and c.type in
                                        ("FOR", "TO", "BY", "DO", "END_FOR"))]
        var = str(items[0])
        lo, hi = items[1], items[2]
        step = items[3] if len(items) == 5 else None
        body = items[-1][1]
        return ("for", var, lo, hi, step, body)

    def while_stmt(self, ch):
        return ("while", self._new_bid(ch[0].line), ch[1], ch[3][1])

    def repeat_stmt(self, ch):
        return ("repeat", self._new_bid(ch[0].line), ch[1][1], ch[3])

    def return_stmt(self, _):
        return ("return",)

    def exit_stmt(self, _):
        return ("exit",)

    # ---- expressions
    def num(self, ch):
        return ("num", _parse_int(ch[0]))

    def based(self, ch):
        base, digits = str(ch[0]).split("#")
        return ("num", int(digits.replace("_", ""), int(base)))

    def real(self, ch):
        return ("num", float(str(ch[0]).replace("_", "")))

    def time(self, ch):
        return ("num", parse_time_literal(str(ch[0])))

    def typed(self, ch):
        return ("num", _parse_typed(str(ch[0])))

    def true(self, _):
        return ("num", True)

    def false(self, _):
        return ("num", False)

    def ref(self, ch):
        return ("ref", ch[0])

    def call(self, ch):
        return ("call", str(ch[0]), [c for c in ch[1:] if c is not None])

    def not_(self, ch):
        return ("not", ch[1])

    def neg(self, ch):
        if ch[0][0] == "num" and not isinstance(ch[0][1], bool):
            return ("num", -ch[0][1])
        return ("neg", ch[0])

    def or_(self, ch):
        return ("bin", "OR", ch[0], ch[2])

    def xor_(self, ch):
        return ("bin", "XOR", ch[0], ch[2])

    def and_(self, ch):
        return ("bin", "AND", ch[0], ch[-1])

    def cmp_(self, ch):
        return ("bin", str(ch[1]), ch[0], ch[2])

    def arith(self, ch):
        return ("bin", str(ch[1]).upper(), ch[0], ch[2])


def _bids_in(stmts):
    out = set()
    for s in stmts or []:
        if s[0] == "if":
            for bid, _, body in s[1]:
                out.add(bid)
                out |= _bids_in(body)
            out |= _bids_in(s[2])
        elif s[0] == "case":
            for bid, _, body in s[2]:
                out.add(bid)
                out |= _bids_in(body)
            out |= _bids_in(s[3])
        elif s[0] == "for":
            out |= _bids_in(s[5])
        elif s[0] == "while":
            out.add(s[1])
            out |= _bids_in(s[3])
        elif s[0] == "repeat":
            out.add(s[1])
            out |= _bids_in(s[2])
    return out


def _regions(stmts, reg):
    """reg[(bid, outcome)] = branch ids syntactically controlled by that outcome."""
    for s in stmts or []:
        if s[0] in ("if", "case"):
            arms = s[1] if s[0] == "if" else s[2]
            els = s[2] if s[0] == "if" else s[3]
            for i, (bid, _, body) in enumerate(arms):
                reg[(bid, True)] = _bids_in(body)
                rest = set()
                for bid2, _, body2 in arms[i + 1:]:
                    rest.add(bid2)
                    rest |= _bids_in(body2)
                reg[(bid, False)] = rest | _bids_in(els)
                _regions(body, reg)
            _regions(els, reg)
        elif s[0] == "for":
            _regions(s[5], reg)
        elif s[0] == "while":
            reg[(s[1], True)] = _bids_in(s[3])
            _regions(s[3], reg)
        elif s[0] == "repeat":
            _regions(s[2], reg)
    return reg


def parse_library(src: str) -> dict:
    """Parse all POUs of a source text. Returns name -> Pou (each sharing the library)."""
    tree = _PARSER.parse(src)
    t = _ToAst()
    pous = t.transform(tree)
    lib = {}
    for p in pous:
        if isinstance(p, Pou):
            p.regions = _regions(p.body, {})
            lib[p.name] = p
    all_lines, all_regions = {}, {}
    for p in lib.values():
        all_lines.update(p.branch_lines)
        all_regions.update(p.regions)
    for p in lib.values():
        p.library = lib
        # branches of every POU in the file count (dependencies are part of the unit)
        p.branch_lines = all_lines
        p.regions = all_regions
    return lib


def parse_program(src: str, name: str | None = None) -> Pou:
    """Parse a file and return the unit under test: `name`, or the last POU in the file."""
    lib = parse_library(src)
    if name is not None:
        return lib[name.upper()]
    return list(lib.values())[-1]


def parse_file(path: str, name: str | None = None) -> Pou:
    with open(path, encoding="utf-8", errors="replace") as f:
        return parse_program(f.read(), name)
