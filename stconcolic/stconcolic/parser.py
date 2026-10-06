"""Parse a subset of IEC 61131-3 Structured Text into a small tuple-based AST.

AST shapes
----------
Program: dataclass with name, vars (list of VarDecl), body (list of stmts), n_branches
Statements:
    ('assign', [names], expr)
    ('fbcall', inst, [(param, expr)])
    ('if', [(bid, cond, body)], else_body | None)
    ('case', sel_expr, [(bid, [labels], body)], else_body | None)   labels: ('one', v) | ('range', lo, hi)
    ('for', var, lo, hi, step|None, body)
Expressions:
    ('num', int) ('bool', bool) ('ref', [names]) ('not', e) ('neg', e)
    ('bin', op, a, b)  op in AND OR XOR = <> < > <= >= + - * / MOD
    ('call', fname, [args])
Every IF/ELSIF condition and every CASE arm gets a unique branch id (bid).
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
    kind: str        # VAR_INPUT, VAR_OUTPUT, VAR, ...
    name: str
    type: str        # upper-case type name, e.g. BOOL, INT, TIME, TON
    init: tuple | None


@dataclass
class Program:
    name: str
    vars: list
    body: list
    branch_lines: dict = field(default_factory=dict)  # bid -> source line

    @property
    def n_branch_outcomes(self):
        return 2 * len(self.branch_lines)

    def inputs(self):
        return [v for v in self.vars if v.kind == "VAR_INPUT"]


_TIME_RE = re.compile(r"(\d+(?:\.\d+)?)(ms|d|h|m|s)", re.I)
_UNIT_MS = {"d": 86_400_000, "h": 3_600_000, "m": 60_000, "s": 1000, "ms": 1}


def parse_time_literal(text: str) -> int:
    """T#1m30s500ms -> milliseconds."""
    body = text.split("#", 1)[1].replace("_", "")
    total = 0.0
    pos = 0
    for m in _TIME_RE.finditer(body):
        if m.start() != pos:
            raise ValueError(f"bad time literal {text}")
        total += float(m.group(1)) * _UNIT_MS[m.group(2).lower()]
        pos = m.end()
    if pos != len(body):
        raise ValueError(f"bad time literal {text}")
    return int(round(total))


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

    # ---- declarations
    def var_decl(self, ch):
        names = [str(c) for c in ch if isinstance(c, Token) and c.type == "NAME"]
        init = ch[-1] if not isinstance(ch[-1], Token) else None
        typ = names[-1].upper()
        return [(n, typ, init) for n in names[:-1]]

    def var_block(self, ch):
        kind = str(ch[0]).upper()
        out = []
        for decls in ch[1:]:
            if isinstance(decls, list):
                out += [VarDecl(kind, n, t, i) for (n, t, i) in decls]
        return out

    def pou(self, ch):
        name = str(ch[1])
        vars_, body = [], []
        for c in ch[2:]:
            if isinstance(c, list) and c and isinstance(c[0], VarDecl):
                vars_ += c
            elif isinstance(c, tuple) and c[0] == "stmts":
                body = c[1]
        return Program(name, vars_, body, dict(self.lines))

    def start(self, ch):
        return ch

    # ---- statements
    def stmt_list(self, ch):
        return ("stmts", [s for s in ch if s is not None])

    def empty(self, _):
        return None

    def lvalue(self, ch):
        return [str(c) for c in ch]

    def assign(self, ch):
        return ("assign", ch[0], ch[1])

    def arg(self, ch):
        return (str(ch[0]), ch[1])

    def fbcall(self, ch):
        return ("fbcall", str(ch[0]), [a for a in ch[1:] if a is not None])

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
        return ("one", int(ch[0]))

    def label_range(self, ch):
        return ("range", int(ch[0]), int(ch[1]))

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
        # FOR NAME := e TO e [BY e] DO stmts END_FOR
        items = [c for c in ch if not (isinstance(c, Token) and c.type in
                                        ("FOR", "TO", "BY", "DO", "END_FOR"))]
        var = str(items[0])
        lo, hi = items[1], items[2]
        step = items[3] if len(items) == 5 else None
        body = items[-1][1]
        return ("for", var, lo, hi, step, body)

    # ---- expressions
    def num(self, ch):
        return ("num", int(ch[0]))

    def time(self, ch):
        return ("num", parse_time_literal(str(ch[0])))

    def true(self, _):
        return ("bool", True)

    def false(self, _):
        return ("bool", False)

    def ref(self, ch):
        return ("ref", ch[0])

    def call(self, ch):
        return ("call", str(ch[0]).upper(), [c for c in ch[1:] if c is not None])

    def not_(self, ch):
        return ("not", ch[1])

    def neg(self, ch):
        return ("neg", ch[0])

    def _bin(self, ch, op=None):
        return ("bin", op or str(ch[1]).upper(), ch[0], ch[2])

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
    return reg


def parse_program(src: str) -> Program:
    tree = _PARSER.parse(src)
    pous = _ToAst().transform(tree)
    progs = [p for p in pous if isinstance(p, Program)]
    prog = progs[0]
    prog.regions = _regions(prog.body, {})
    return prog


def parse_file(path: str) -> Program:
    with open(path) as f:
        return parse_program(f.read())
