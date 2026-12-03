"""Test-generation engines.

All engines share the same interpreter and the same *ground truth*: every generated test is
replayed concretely with exact timer semantics and only that replay counts for coverage.

  accel     (ours)  concolic search over input *segments*; cycles inside a segment that
                    stutter (same path, same discrete state, only timer ET moving) are
                    compressed into a run whose length L is a symbolic solver variable.
  unroll            classic multi-cycle concolic testing: one symbolic input vector per cycle,
                    tests are extended one cycle at a time (no notion of time beyond cycles).
  statepool         STAutoTester / PLCAutoTester style: BFS over concrete PLC states
                    (all non-input variables incl. timer internals), single-cycle DSE per state.
  freeq             SymPLC style: like unroll, but each timer's Q/ET is an unconstrained
                    symbolic value every cycle. Reports *claimed* coverage (under the
                    abstraction) and *real* coverage (replay).
"""
from __future__ import annotations

import heapq
import math
import re
import random
import os
import itertools
import time
from collections import deque

import z3

from .cval import ADD, MUL, lift
from .fblib import FB_TYPES
from .interp import Interp, State, NOW, INT_RANGES


def _mant(x, bits):
    """Float x as (integer mantissa m, ulp exponent e) with x = m * 2^e and
    2^(bits-1) <= |m| < 2^bits (normal numbers of a `bits`-bit significand), else None."""
    if x == 0 or not math.isfinite(x):
        return None
    fr, ex = math.frexp(x)                  # x = fr * 2^ex, 0.5 <= |fr| < 1
    e = ex - bits
    m = math.ldexp(fr, bits)
    if m != int(m) or e < -1000:
        return None
    return int(m), e


class Budget:
    """CPU-time budget of the current process (z3 runs in-process), so that parallel jobs on
    a shared machine do not distort the comparison. Set STC_WALLCLOCK=1 for wall-clock."""
    clock = staticmethod(time.time if os.environ.get("STC_WALLCLOCK") else time.process_time)

    def __init__(self, seconds):
        self.t0 = self.clock()
        self.seconds = seconds

    def elapsed(self):
        return self.clock() - self.t0

    def out(self):
        return self.elapsed() > self.seconds


class EngineBase:
    name = "base"

    def __init__(self, prog, dt_ms=10, seconds=30, solver_timeout_ms=2000, seed=0):
        self.prog = prog
        self.it = Interp(prog, dt_ms)
        self.seconds = seconds
        self.seed = seed
        self.rng = random.Random(seed)
        self.solver_timeout = solver_timeout_ms
        self.covered = {}            # (bid, outcome) -> time first covered
        self.log = []                # (elapsed, n_covered)
        self.tests = []              # executed tests (engine-specific representation)
        self.n_solver = 0
        self.n_cycles = 0            # concrete cycles executed
        self.max_depth_cycles = 0
        self.unsat = {}              # flip target -> number of UNSAT results
        self.unsat_limit = 10**9    # disabled; prefix-signature dedup is used instead
        self.attempted = set()
        self.witness = {}            # (bid, outcome) -> first test covering it
        self.overflows = {}          # source line of an integer overflow -> time first found

    # ---- shared helpers
    def note_cov(self, path, budget, test=None):
        """Record coverage; `test` (segment form [(inputs, repeat)]) becomes the witness of
        every outcome it covers first. The witness set is the engine's reduced test suite."""
        new = False
        for b in path:
            if test is not None and b not in self.witness:
                if callable(test):
                    test = test()
                self.witness[b] = test
            if b not in self.covered:
                self.covered[b] = budget.elapsed()
                if isinstance(b[0], tuple):          # overflow check ('OV', site)
                    if b[1] and b[0][0] == "OV":
                        self.overflows[b[0][1]] = budget.elapsed()
                else:
                    new = True
        if new:
            self.log.append((budget.elapsed(), self.n_branch_cov()))
        return new

    def n_branch_cov(self):
        return sum(1 for b in self.covered if not isinstance(b[0], tuple))

    def worth(self, bid, outcome, cov=None):
        """Is flipping a branch to `outcome` useful? True if that outcome, or any branch
        outcome syntactically controlled by it, is still uncovered (path-filter heuristic in
        the spirit of STAutoTester's redundant-path pruning; used by every engine)."""
        cov = self.covered if cov is None else cov
        limit = 8 if isinstance(bid, tuple) else self.unsat_limit
        if self.unsat.get((bid, outcome), 0) >= limit:
            return False  # gave up on this flip after repeated UNSAT (likely infeasible)
        if isinstance(bid, tuple) and (not outcome or bid[1].endswith("unsigned-")
                                       or not self.it.hunt_overflows):
            return False  # never aim at avoiding an overflow, nor at intended unsigned wraps
        if (bid, outcome) not in cov:
            return True
        for b in self.prog.regions.get((bid, outcome), ()):
            if (b, True) not in cov or (b, False) not in cov:
                return True
        return False

    def solve(self, constraints, target=None, minimize=None):
        self.n_solver += 1
        if minimize is not None:
            s = z3.Optimize()
            s.set("timeout", self.solver_timeout)
            s.set("random_seed", self.seed)
            s.add(*constraints)
            s.minimize(minimize)
        else:
            s = z3.Solver()
            s.set("timeout", self.solver_timeout)
            s.set("random_seed", self.seed)
            s.add(*constraints)
        r = s.check()
        if r == z3.sat:
            return s.model()
        if r == z3.unknown and minimize is not None:
            # optimisation timed out: any model is better than none
            s = z3.Solver()
            s.set("timeout", self.solver_timeout)
            s.set("random_seed", self.seed)
            s.add(*constraints)
            if s.check() == z3.sat:
                return s.model()
        if target is not None and r == z3.unsat:
            self.unsat[target] = self.unsat.get(target, 0) + 1
        return None

    def initial_inputs(self):
        """Seed 0: declared defaults. Other seeds: random values (small ranges, as typical
        random initial inputs of concolic testers)."""
        inp = self.it.default_inputs()
        if self.seed == 0:
            return inp
        out = {}
        for d in self.it.inputs:
            v = inp[d.name]
            if isinstance(v, bool):
                out[d.name] = self.rng.random() < 0.5
            elif isinstance(v, float):
                out[d.name] = round(self.rng.uniform(-100, 100), 3)
            else:
                enum = self.it.tt.enums.get(self.it.base_type(d.type))
                out[d.name] = self.rng.choice(list(enum.values())) if enum else self.rng.randint(0, 100)
        return out

    def random_inputs(self, rng, nonzero=False):
        """A random input vector (BOOLs mostly TRUE so that enables are on, small numbers)."""
        out = {}
        lo = 1 if nonzero else 0
        for d in self.it.inputs:
            v = self.it.default_inputs()[d.name]
            if isinstance(v, bool):
                out[d.name] = rng.random() < 0.7
            elif isinstance(v, float):
                out[d.name] = round(rng.choice([rng.uniform(0.05, 1), rng.uniform(lo, 100)]), 3)
            else:
                enum = self.it.tt.enums.get(self.it.base_type(d.type))
                out[d.name] = rng.choice(list(enum.values())) if enum else rng.randint(lo, 100)
        return out

    def input_constraints(self, syms):
        out = []
        for name, sym in syms.items():
            out += self.it.input_domain(name, sym)
        return out

    def concrete_run(self, seq):
        """seq: list of input dicts (one per cycle). Returns (coverage set, final state)."""
        st = self.it.init_state()
        cov = set()
        for inp in seq:
            rec = []
            self.it.cycle(st, {k: (v, None) for k, v in inp.items()}, rec)
            cov.update((b, o) for b, o, *_ in rec)
        self.n_cycles += len(seq)
        return cov, st

    def result(self):
        return {
            "engine": self.name,
            "covered": self.n_branch_cov(),
            "overflows": {str(k): v for k, v in sorted(self.overflows.items())},
            "total": self.prog.n_branch_outcomes,
            "log": self.log,
            "tests": len(self.tests),
            "solver_calls": self.n_solver,
            "cycles_executed": self.n_cycles,
            "max_test_cycles": self.max_depth_cycles,
            "covered_set": sorted(b for b in self.covered if not isinstance(b[0], tuple)),
            "suite": self.suite(),
        }

    def suite(self):
        """Distinct witness tests in segment form [(inputs, repeat), ...]."""
        out, seen = [], set()
        for t in self.witness.values():
            if id(t) not in seen:
                seen.add(id(t))
                out.append([[dict(i), r] for i, r in t])
        return out


def _var_ids(exprs):
    """ids of the uninterpreted constants occurring in the given z3 expressions."""
    out, seen, todo = set(), set(), list(exprs)
    while todo:
        e = todo.pop()
        i = e.get_id()
        if i in seen:
            continue
        seen.add(i)
        if z3.is_const(e):
            if e.decl().kind() == z3.Z3_OP_UNINTERPRETED:
                out.add(i)
        else:
            todo.extend(e.children())
    return out


class _Budget(Exception):
    """A lasso probe exceeded its executed-cycle budget."""


class RoundRobin:
    """Two priority queues (branch flips, test extensions) served alternately so that deep
    exploration (extension) is not starved by a long tail of flip candidates."""

    def __init__(self, ratio=8, rng=None):
        self.rng = rng
        self.q = {"neg": [], "ext": []}
        self.cnt = itertools.count()
        self.turn = 0
        self.ratio = ratio  # flips served per extension

    def push(self, kind, prio, payload):
        tie = self.rng.random() if self.rng is not None else 0
        heapq.heappush(self.q[kind], (prio, tie, next(self.cnt), payload))

    def __bool__(self):
        return bool(self.q["neg"] or self.q["ext"])

    def pop(self):
        self.turn += 1
        want = "ext" if self.turn % (self.ratio + 1) == 0 else "neg"
        if not self.q[want]:
            want = "neg" if want == "ext" else "ext"
        return want, heapq.heappop(self.q[want])[3]


def _mval(model, sym, default):
    v = model.eval(sym, model_completion=False)
    if z3.is_true(v):
        return True
    if z3.is_false(v):
        return False
    if z3.is_int_value(v):
        return v.as_long()
    if z3.is_rational_value(v):
        return float(v.as_fraction())
    if z3.is_algebraic_value(v):
        return float(v.approx(10).as_fraction())
    return default


# =====================================================================================
# Segment-based concolic search (ours = with stutter compression, unroll = without)
# =====================================================================================
class SegmentConcolic(EngineBase):
    """A test is a list of segments (inputs, repeat). Inputs are held constant within a
    segment. With compress=True, stutter runs inside a segment get a symbolic length."""
    name = "accel"
    compress = True
    ext_repeat = 2

    def __init__(self, prog, max_segments=24, max_cycles=None, max_run=2 ** 36, **kw):
        super().__init__(prog, **kw)
        self.max_run = max_run  # cap on a single run length (100k cycles = 16.7 min @ 10ms)
        self.max_total_cycles = 2 ** 37
        self.fast_forward = self.compress
        self.rr_ratio = int(os.environ.get("RR_RATIO", 8))
        self.validate_max = 400_000      # per witness test (cycle-by-cycle replay)
        self.validate_seconds = 60
        self.max_segments = max_segments
        self.max_cycles = max_cycles
        self.seen = set()
        from .monotone import check
        self.monotone, self.mono_reasons = check(prog)   # guards concrete fast-forward
        self._ff_cache = {}
        self.ff_reject_reasons = set()
        if not self.monotone:
            # without fast-forward every cycle is executed: keep generated tests tractable
            self.max_run = min(self.max_run, 200_000)
            self.max_total_cycles = min(self.max_total_cycles, 2_000_000)
        self.use_splits = True
        self.deep_hold = (20_000,)
        self.max_sym_groups = 200     # symbolic pass covers at most this many groups
        self.lasso = True             # periodic (lasso) acceleration
        self.lasso_max_period = 20
        self.max_exec_per_test = 400_000   # executed (non-skipped) cycles per test
        self.skipped_tests = 0
        self.lasso_probe_cycles = 5_000   # executed-cycle budget of one lasso probe
        # mantissa-affine acceleration of REAL/LREAL accumulators (x := x + c): within one
        # binade a float is an integer multiple of its ulp, so it evolves affinely
        self.float_accel = False
        self.float_sym_rate = False   # True: increment symbolic too (nonlinear L * rate)
        # seed tests: random input vectors held for a long time (hunting for uptime-
        # dependent numeric bugs whose trigger is not a branch the solver could aim at)
        self.seed_holds = ()          # hold lengths in cycles
        # solver-directed stall hunting: when a test feeds a REAL accumulator (activation
        # target ('ACT', site) of the interpreter), hold its last inputs this long
        self.stall_holds = ()
        self.stall_tries = 3          # holds per accumulator site (different activating tests)
        # inputs that a solver query does not mention keep their previous value
        self.keep_unrelated = False
        self._act_tries = {}
        self.deadline = None          # wall-clock limit for _run_cycles (tools only)
        self._stalled = set()         # source lines whose stall has been reached
        self.seed_hold_vectors = 4    # random vectors
        self.seed_hold_single = 10    # plus: defaults with one input changed

    # ---- execution
    @staticmethod
    def _is_int(c):
        return isinstance(c, int) and not isinstance(c, bool)

    def signature(self, prev, st, path):
        """Stutter signature of one cycle: path, non-integer state, the per-cycle *delta* of
        every integer variable (affine evolution, e.g. the clock or `cnt := cnt + 1`), and the
        discrete (non-ET) fields of standard FBs. Equal signatures on consecutive cycles mean
        the cycles are identical up to affine growth of integers and timer ET."""
        nonnum, delta = [], []
        pv = prev.v
        fa = self.float_accel
        for k, p in st.v.items():
            c = p[0]
            if self._is_int(c) and k in pv and self._is_int(pv[k][0]):
                delta.append((k, c - pv[k][0]))
            elif fa and isinstance(c, float) and k in pv and c != pv[k][0] \
                    and self._same_binade(k, pv[k][0], c):
                # moving float inside one binade: (binade, exact delta) instead of the value
                delta.append((k, c - pv[k][0]))
                nonnum.append((k, math.frexp(c)[1]))
            else:
                nonnum.append((k, c))
        nonnum.sort()
        delta.sort()
        fbd = []
        for inst in sorted(st.fb):
            t, f = st.fb[inst]
            skip = FB_TYPES[t].TIME_FIELDS
            fbd.append(tuple((n, p[0]) for n, p in sorted(f.items()) if n not in skip))
        return (path, tuple(nonnum), tuple(delta), tuple(fbd))

    def _fbits(self, k):
        return 53 if self.it.base_type(self.it.types.get(k)) == "LREAL" else 24

    def _same_binade(self, k, a, b):
        """Both floats are normal, have the same sign and exponent (hence the same ulp)."""
        if not (isinstance(a, float) and math.isfinite(a) and math.isfinite(b)) or a == 0 or b == 0:
            return False
        return (a > 0) == (b > 0) and math.frexp(a)[1] == math.frexp(b)[1] \
            and _mant(a, self._fbits(k)) is not None and _mant(b, self._fbits(k)) is not None

    def _advance_float(self, st, k, d, kpair, dsym=None):
        """x + n*d computed exactly on the mantissa (x and d are multiples of ulp(x)).
        Symbolically the increment is `dsym` (the increment as a term over the inputs, so
        that the solver can choose the rate together with the run length) or the constant d."""
        c, sym = st.v[k]
        mx = _mant(c, self._fbits(k))
        if mx is None:
            return
        m, e = mx
        md = math.ldexp(d, -e)
        nc = math.ldexp(m + kpair[0] * int(md), e)
        ns = sym
        if kpair[1] is not None:
            base = sym if sym is not None else z3.RealVal(c)
            ns = base + z3.ToReal(kpair[1]) * (dsym if dsym is not None else z3.RealVal(d))
        st.v[k] = (nc, ns)

    def _advance_all(self, st, kpair, delta, fsym=None):
        """State after k more stutter cycles: FB timers via advance(), integers affinely."""
        for _, (t, f) in st.fb.items():
            FB_TYPES[t].advance(f, kpair, self.it.dt)
        if kpair[1] is None and kpair[0] == 0:
            return
        types = self.it.types
        for k, d in delta:
            if isinstance(d, float):
                if k in st.v:
                    self._advance_float(st, k, d, kpair, fsym.get(k) if fsym else None)
                continue
            if d != 0 and k in st.v:
                v = ADD(st.v[k], MUL(kpair, (d, None)))
                if self.it.wrap and k in types:
                    v = self.it.wrap_to(v, self.it.base_type(types[k]))
                st.v[k] = v

    def _wrap_cap(self, st, delta):
        """Largest number of cycles that can be skipped without any integer variable (or the
        32-bit ms / us clock) crossing its wrap-around boundary; the wrapping cycle itself is
        then executed concretely."""
        cap = None
        types = self.it.types
        for k, d in delta:
            if d == 0 or k not in st.v:
                continue
            v = st.v[k][0]
            if isinstance(d, float):
                # binade cap: the mantissa must stay in [2^(p-1), 2^p - 1]; the cycle that
                # leaves the binade (where the ulp, hence the rounded increment, changes) is
                # executed concretely
                bits = self._fbits(k)
                mx = _mant(v, bits) if isinstance(v, float) else None
                if mx is None:
                    return 0
                m, e = mx
                md = math.ldexp(d, -e)
                if md != int(md) or md == 0:
                    return 0
                md = int(md)
                if m < 0:
                    m, md = -m, -md
                c = (2 ** bits - 1 - m) // md if md > 0 else (m - 2 ** (bits - 1)) // (-md)
                cap = c if cap is None else min(cap, c)
                continue
            if not self.it.wrap:
                continue
            if k == NOW:
                used = self.it.clock_used
                bounds = []
                if used & {"T_PLC_MS", "TIME"}:
                    bounds.append((2 ** 32 - 1 - (v % 2 ** 32)) // d)
                if "T_PLC_US" in used:
                    bounds.append((2 ** 32 - 1 - ((v * 1000) % 2 ** 32)) // (d * 1000))
                if not bounds:
                    continue
                c = min(bounds)
            else:
                rng = INT_RANGES.get(self.it.base_type(types.get(k)))
                if rng is None:
                    continue
                c = (rng[1] - v) // d if d > 0 else (v - rng[0]) // (-d)
            cap = c if cap is None else min(cap, c)
        return cap

    def _ff_safe(self, delta, lasso_state=None, path=None):
        """Run-specific convexity check (rates.py): seeded with the per-step deltas of the
        run, so counters and same-rate differences are handled precisely. `delta`: pairs
        (flat key, per-step delta); for lasso, `lasso_state` lists all integer keys (absent
        ones are constant per period) and FB fields are part of the delta."""
        nz = tuple(sorted((k, d) for k, d in delta if d != 0))
        key = (lasso_state is not None, nz, path)
        r = self._ff_cache.get(key)
        if r is None:
            from .rates import check_run
            deltas = {}
            if lasso_state is not None:
                for k, p in lasso_state.v.items():
                    if self._is_int(p[0]):
                        deltas[k] = 0
                for inst, (t, f) in lasso_state.fb.items():
                    for n, p in f.items():
                        if self._is_int(p[0]):
                            deltas[f"{inst}.{n}"] = 0
            deltas.update(dict(delta))
            clock = deltas.get(NOW, 0)
            ok, why = check_run(self.it, deltas, clock, fb_in_delta=lasso_state is not None,
                                path=path)
            r = self._ff_cache[key] = ok
            if not ok:
                self.ff_reject_reasons.update(why[:3])
        return r

    def _fast_forward(self, st, cin, sig, remaining):
        """Concrete time acceleration. `st` is the state after a confirmed stutter cycle.
        Find the largest j <= remaining such that the j-th next cycle still has the same
        signature; by monotonicity of the (affine / min-saturated) time predicates, all cycles
        in between then stutter too. Gallop + binary search: O(log j) executed cycles."""
        it = self.it
        delta = sig[2]
        if not self._ff_safe(delta, path=frozenset(sig[0])):
            return None
        if it.wrap or self.float_accel:
            cap = self._wrap_cap(st, delta)
            if cap is not None:
                remaining = min(remaining, cap)
                if remaining < 1:
                    return None

        def probe(j):
            s = st.copy()
            self._advance_all(s, (j - 1, None), delta)
            start = s.copy()
            rec = []
            it.cycle(s, cin, rec)
            self.n_cycles += 1
            path = tuple((b, o) for b, o, *_ in rec)
            return self.signature(start, s, path) == sig, start, s

        lo, best, hi, j = 0, None, None, 1
        while True:
            j = min(j, remaining)
            ok, a, b = probe(j)
            if not ok:
                hi = j
                break
            lo, best = j, (j, a, b)
            if j == remaining:
                break
            j *= 2
        while hi is not None and hi - lo > 1:
            mid = (lo + hi) // 2
            ok, a, b = probe(mid)
            if ok:
                lo, best = mid, (mid, a, b)
            else:
                hi = mid
        return best

    # ---- lasso (periodic) acceleration
    def _state_diff(self, a, b):
        """Integer delta b - a over variables and FB fields, or None if a non-integer part
        differs (then b is not an affine successor of a)."""
        d = []
        for k, p in b.v.items():
            c0, c1 = a.v[k][0], p[0]
            if self._is_int(c1) and self._is_int(c0):
                if c1 != c0:
                    d.append(("v", k, c1 - c0))
            elif c0 != c1:
                return None
        for inst, (t, f) in b.fb.items():
            fa = a.fb[inst][1]
            for n, p in f.items():
                c0, c1 = fa[n][0], p[0]
                if self._is_int(c1) and self._is_int(c0):
                    if c1 != c0:
                        d.append(("f", (inst, n), c1 - c0))
                elif c0 != c1:
                    return None
        return tuple(d)

    def _apply_delta(self, st, delta, kpair):
        types = self.it.types
        for kind, key, d in delta:
            if kind == "v":
                v = ADD(st.v[key], MUL(kpair, (d, None)))
                if self.it.wrap and key in types:
                    v = self.it.wrap_to(v, self.it.base_type(types[key]))
                st.v[key] = v
            else:
                inst, n = key
                st.fb[inst][1][n] = ADD(st.fb[inst][1][n], MUL(kpair, (d, None)))

    def _try_lasso(self, groups, seg_first, cin, k, remaining, cov):
        """groups[-1] just started with state S_c. If the P groups before it repeat the P
        groups before those (same signatures and lengths) and the period-start states differ
        by the same integer delta D, skip whole periods: probe J periods ahead (state
        S_c + (J-1)·D, then one concrete period) and accept the largest J whose probe period
        has the same shape and delta (gallop + binary search, as for stutter runs)."""
        gs = groups
        n = len(gs) - 1 - seg_first          # closed groups of this segment
        Sc = gs[-1][1]
        for P in range(1, min(self.lasso_max_period, n // 2) + 1):
            if gs[-1 - P][3] != gs[-1][3] or gs[-1 - 2 * P][3] != gs[-1][3]:
                continue                     # cheap filter: period must start alike
            per = gs[-1 - P:-1]
            prev = gs[-1 - 2 * P:-1 - P]
            if any(isinstance(g[3], tuple) and g[3] and g[3][0] == "LASSO" for g in per + prev):
                continue
            if [(g[3], g[4]) for g in per] != [(g[3], g[4]) for g in prev]:
                continue
            if gs[-1][3] != per[0][3]:
                continue
            Sa, Sb = prev[0][1], per[0][1]
            d1, d2 = self._state_diff(Sa, Sb), self._state_diff(Sb, Sc)
            if d1 is None or d1 != d2 or not d1:
                continue
            if not self._ff_safe(tuple((k if kind == "v" else f"{k[0]}.{k[1]}", d)
                                       for kind, k, d in d1), lasso_state=Sb,
                                 path=frozenset(p for g in per if isinstance(g[3][0], tuple)
                                                for p in g[3][0])):
                continue
            Lp = sum(g[4] for g in per)
            jmax = remaining // Lp
            if jmax < 2:
                return None
            shape = [(g[3], g[4]) for g in per]

            def probe(j):
                s = Sc.copy()
                self._apply_delta(s, d1, (j - 1, None))
                start = s.copy()
                tg, tc = [], set()
                try:
                    end = self._run_cycles(s, cin, k, Lp, tg, tc, 0, lasso=False,
                                           max_exec=self.lasso_probe_cycles)
                except (KeyError, IndexError, ZeroDivisionError, RecursionError, _Budget):
                    return False, None, None, None   # unreachable or too expensive to probe
                ok = [(g[3], g[4]) for g in tg] == shape and self._state_diff(start, end) == d1
                return ok, tg, tc, end

            lo, best, hi, j = 1, None, None, 2
            while True:
                j = min(j, jmax)
                ok, tg, tc, end = probe(j)
                if not ok:
                    hi = j
                    break
                lo, best = j, (j, tg, tc, end)
                if j == jmax:
                    break
                j *= 2
            while hi is not None and hi - lo > 1:
                mid = (lo + hi) // 2
                ok, tg, tc, end = probe(mid)
                if ok:
                    lo, best = mid, (mid, tg, tc, end)
                else:
                    hi = mid
            if best is None:
                return None
            j, tg, tc, end = best
            gs.pop()                                     # S_c group is re-created by the probe
            gs.append([k, Sc, None, ("LASSO", d1, Lp), (j - 1) * Lp])
            gs.extend(tg)
            cov.update(tc)
            return end, j * Lp
        return None

    def _run_cycles(self, st, cin, k, n, groups, cov, seg_first, lasso=True, max_exec=None):
        """Execute n cycles with constant inputs (segment k), grouping stutter runs (with
        fast-forward) and, if enabled, skipping repeated periods (lasso acceleration)."""
        it = self.it
        ff_ok = self.fast_forward
        r = 0
        n0 = self.n_cycles
        while r < n:
            if max_exec is not None and self.n_cycles - n0 > max_exec:
                raise _Budget()
            if self.deadline is not None and time.time() > self.deadline:
                raise _Budget()
            start = st.copy()
            rec = []
            it.cycle(st, cin, rec)
            self.n_cycles += 1
            r += 1
            path = tuple((b, o) for b, o, *_ in rec)
            cov.update(path)
            sig = self.signature(start, st, path) if self.compress else None
            g = groups[-1] if groups else None
            if self.compress and g and g[0] == k and g[3] == sig:
                g[2] = start
                g[4] += 1
                if ff_ok and r < n:
                    res = self._fast_forward(st, cin, sig, n - r)
                    if res is not None:
                        j, lstart, end = res
                        g[2] = lstart
                        g[4] += j
                        st = end
                        r += j
            else:
                groups.append([k, start, start, sig, 1])
                if lasso and self.lasso and ff_ok and n - r + 1 >= 4:
                    res = self._try_lasso(groups, seg_first, cin, k, n - r + 1, cov)
                    if res is not None:
                        st, used = res
                        r += used - 1
        return st

    def execute(self, test, budget):
        it = self.it
        st = it.init_state()
        groups = []  # [seg, first_start_state, last_start_state, signature, length]
        cov = set()
        n_exec0 = self.n_cycles
        for k, (inp, rep) in enumerate(test):
            cin = {n: (v, None) for n, v in inp.items()}
            st = self._run_cycles(st, cin, k, rep, groups, cov, len(groups),
                                  max_exec=self.max_exec_per_test - (self.n_cycles - n_exec0))
        total = sum(r for _, r in test)
        self.max_depth_cycles = max(self.max_depth_cycles, total)
        self.tests.append(test)
        new = self.note_cov(cov, budget, test)

        # symbolic pass: first cycle of every group, plus last cycle of runs with symbolic length
        insyms = {}
        for k in range(len(test)):
            insyms[k] = {d.name: it.input_sym(d.name, f"s{k}") for d in it.inputs}
        trace = []  # ('A', expr) | ('B', bid, outcome, expr, group, soft)
        for k in insyms:
            for c in self.input_constraints(insyms[k]):
                trace.append(("A", c))
        runvars = {}
        sym = it.init_state()
        lasso = {}
        for gi, (k, first, last, sig, m) in enumerate(groups):
            if gi >= self.max_sym_groups:
                break
            if isinstance(sig, tuple) and sig and sig[0] == "LASSO":
                # (m / Lp) skipped periods; the period count is a solver variable
                _, delta, Lp = sig
                K = z3.Int(f"K{gi}")
                runvars[gi] = K
                lasso[gi] = Lp
                trace.append(("A", z3.And(K >= 0, K <= self.max_run // max(Lp, 1))))
                s_state = sym.merge_concrete(first)
                self._apply_delta(s_state, delta, (m // Lp, K))
                sym = s_state
                continue
            inp = {n: (test[k][0][n], insyms[k][n]) for n in test[k][0]}
            s_state = sym.merge_concrete(first)
            fkeys = [k2 for k2, d in sig[2] if isinstance(d, float)] if m >= 2 else ()
            pre = {k2: s_state.v[k2] for k2 in fkeys}
            rec = []
            it.cycle(s_state, inp, rec)
            trace += [("B", b, o, e, gi, soft) for b, o, e, soft in rec if e is not None]
            if m >= 2:
                L = z3.Int(f"L{gi}")
                runvars[gi] = L
                trace.append(("A", z3.And(L >= 2, L <= self.max_run)))
                fsym = {}
                for k2 in fkeys:     # symbolic per-cycle increment of float accumulators
                    a, b = pre[k2], s_state.v[k2]
                    if (a[1] is not None or b[1] is not None) and self.float_sym_rate:
                        fsym[k2] = z3.simplify(lift(b) - lift(a))
                self._advance_all(s_state, (m - 2, L - 2), sig[2], fsym)
                s_state = s_state.merge_concrete(last)
                rec = []
                it.cycle(s_state, inp, rec)
                trace += [("B", b, o, e, gi, soft) for b, o, e, soft in rec if e is not None]
            sym = s_state
        act = {b for b, o in cov if o and isinstance(b, tuple) and b[0] == "ACT"}
        stalled = {b[1].split(":")[0] for b, o in cov
                   if o and isinstance(b, tuple) and b[1].endswith(":stall")}
        return dict(test=test, trace=trace, groups=[(g[0], g[4]) for g in groups],
                    insyms=insyms, runvars=runvars, new=new, lasso=lasso, act=act,
                    stalled=stalled)

    def concrete_coverage(self, test, max_executed=None, events=None):
        """Branch outcomes covered by a test (fast-forwarded concrete execution only).
        `events` (a set) collects the sites of overflow / stall events that occur."""
        it = self.it
        st = it.init_state()
        cov = set()
        ff_ok = self.fast_forward
        n0 = self.n_cycles
        for k, (inp, rep) in enumerate(test):
            cin = {n: (v, None) for n, v in inp.items()}
            r = 0
            prev_sig = None
            while r < rep:
                start = st.copy()
                rec = []
                it.cycle(st, cin, rec)
                self.n_cycles += 1
                r += 1
                path = tuple((b, o) for b, o, *_ in rec)
                cov.update(p for p in path if not isinstance(p[0], tuple))
                if events is not None:
                    events.update(p[0][1] for p in path
                                  if isinstance(p[0], tuple) and p[0][0] == "OV" and p[1])
                if max_executed and self.n_cycles - n0 >= max_executed:
                    return cov
                if ff_ok and r < rep:
                    sig = self.signature(start, st, path)
                    if sig == prev_sig:
                        res = self._fast_forward(st, cin, sig, rep - r)
                        if res is not None:
                            j, _, end = res
                            st = end
                            r += j
                    prev_sig = sig
        return cov

    def trace_outputs(self, test, max_cycles=None):
        """Outputs (VAR_OUTPUT values) at every *executed* cycle of a test, keyed by cycle
        index; uses fast-forward when the program passes the monotonicity check (skipped
        cycles are stutter cycles). The last cycle of every segment is always executed."""
        it = self.it
        keys = it.output_keys
        st = it.init_state()
        out = {}
        idx = 0
        ff_ok = self.fast_forward
        n0 = self.n_cycles
        for k, (inp, rep) in enumerate(test):
            cin = {n: (v, None) for n, v in inp.items()}
            r = 0
            prev_sig = None
            while r < rep:
                start = st.copy()
                rec = []
                it.cycle(st, cin, rec)
                r += 1
                idx += 1
                out[idx] = tuple(st.v[x][0] for x in keys)
                if max_cycles and self.n_cycles - n0 >= max_cycles:
                    return out
                self.n_cycles += 1
                if ff_ok and r < rep:
                    sig = self.signature(start, st, tuple((b, o) for b, o, *_ in rec))
                    if sig == prev_sig:
                        res = self._fast_forward(st, cin, sig, rep - r)
                        if res is not None:
                            j, _, end = res
                            st = end
                            r += j
                            idx += j
                            out[idx] = tuple(st.v[x][0] for x in keys)
                    prev_sig = sig
        return out

    def splits(self, ex):
        """Exploration move: split a segment inside one of its runs so that inputs can change
        in the middle of a waiting phase (the new boundary's position is itself symbolic,
        because both halves become runs with their own length variables)."""
        out = []
        test, groups = ex["test"], ex["groups"]
        if len(test) + 2 > self.max_segments:
            return out
        offset = {}
        for gi, (k, m) in enumerate(groups):
            before = offset.get(k, 0)
            offset[k] = before + m
            if m >= 6:
                # three-way split: lets the solver both *release* and *re-press* an input
                # inside the waiting phase (e.g. a new rising edge on a held button)
                c1, c2 = before + m // 3, before + (2 * m) // 3
                inp, rep = test[k]
                out.append(test[:k] + [(dict(inp), c1), (dict(inp), c2 - c1), (dict(inp), rep - c2)]
                           + test[k + 1:])
        return out

    def rebuild(self, ex, model, used=None):
        """New test from a model. With `used` (ids of the solver variables that occur in the
        path condition and the flipped target), inputs the query does not mention keep
        their old value instead of whatever the solver picked inside the input domain."""
        test, groups = ex["test"], ex["groups"]
        new = []
        for k, (inp, _) in enumerate(test):
            ninp = {n: (_mval(model, ex["insyms"][k][n], v)
                        if used is None or ex["insyms"][k][n].get_id() in used else v)
                    for n, v in inp.items()}
            rep = 0
            for gi, (gk, m) in enumerate(groups):
                if gk != k:
                    continue
                if gi in ex.get("lasso", {}):
                    rep += max(0, _mval(model, ex["runvars"][gi], m // ex["lasso"][gi])) * ex["lasso"][gi]
                elif gi in ex["runvars"]:
                    rep += max(2, _mval(model, ex["runvars"][gi], m))
                else:
                    rep += m
            new.append((ninp, rep))
        return new

    def key(self, test):
        return tuple((tuple(sorted(i.items())), r) for i, r in test)

    def extend(self, test):
        if len(test) >= self.max_segments:
            return None
        total = sum(r for _, r in test)
        if self.max_cycles and total + self.ext_repeat > self.max_cycles:
            return None
        return test + [(dict(test[-1][0]), self.ext_repeat)]

    # ---- search
    def run(self):
        budget = Budget(self.seconds)
        pq = RoundRobin(self.rr_ratio, self.rng if self.seed else None)
        init = [(self.initial_inputs(), self.ext_repeat)]

        def submit(test, bound):
            k = self.key(test)
            if k in self.seen:
                return
            self.seen.add(k)
            try:
                ex = self.execute(test, budget)
            except _Budget:
                self.skipped_tests += 1       # concrete execution too expensive: drop test
                return
            items = ex["trace"]
            last_ov = {}
            for i in range(bound, len(items)):
                if items[i][0] == "B" and isinstance(items[i][1], tuple):
                    last_ov[items[i][1]] = i
            for i in range(bound, len(items)):
                if items[i][0] == "B":
                    if isinstance(items[i][1], tuple) and last_ov[items[i][1]] != i:
                        continue   # overflow targets: only the last occurrence (after all runs)
                    target = (items[i][1], not items[i][2])
                    if self.worth(*target):
                        # activation targets first: the earliest (least modified) test that
                        # can feed an accumulator gives the cleanest witness
                        act = isinstance(target[0], tuple) and target[0][0] == "ACT"
                        pq.push("neg", -1 if act else len(test), (ex, i))
            ext = self.extend(test)
            if ext is not None:
                pq.push("ext", len(test), ext)
            if self.stall_holds and len(test) < self.max_segments:
                self._stalled |= ex["stalled"]
                for b in sorted(ex["act"]):
                    n = self._act_tries.get(b, 0)
                    if n < self.stall_tries and b[1].split(":")[0] not in self._stalled:
                        self._act_tries[b] = n + 1
                        for h in self.stall_holds:
                            pq.push("ext", -1, test + [(dict(test[-1][0]), h)])
            if self.compress and self.use_splits and ex["new"]:
                for child in self.splits(ex):
                    pq.push("ext", 0, child)   # splits first among exploration moves
            if self.compress and self.deep_hold and ex["new"] and len(test) < self.max_segments:
                # deep hold: keep the last inputs for a long time, to traverse *periodic*
                # behaviour (sampling FBs, pulse generators) that stutter compression
                # cannot collapse
                for h in self.deep_hold:
                    pq.push("ext", len(test) + 1, test + [(dict(test[-1][0]), h)])

        submit(init, 0)
        if self.seed_holds:
            hrng = random.Random(self.seed + 1)
            # declared defaults with one input changed (most FBs run with their defaults and
            # one stimulus), then fully random vectors
            base = self.it.default_inputs()
            vecs = []
            names = [d.name for d in self.it.inputs]
            hrng.shuffle(names)
            for n in names[:self.seed_hold_single]:
                v = dict(base)
                v[n] = self.random_inputs(hrng, nonzero=True)[n] if not isinstance(base[n], bool) \
                    else not base[n]
                vecs.append(v)
            vecs += [self.random_inputs(hrng) for _ in range(self.seed_hold_vectors)]
            for inp in vecs:
                for h in self.seed_holds:
                    pq.push("ext", 1, [(dict(inp), h)])
        while pq and not budget.out():
            kind, payload = pq.pop()
            if kind == "ext":
                submit(payload, 0)
                continue
            ex, i = payload
            items = ex["trace"]
            target = (items[i][1], not items[i][2])
            if not self.worth(*target):
                continue
            sig = (target, len(ex["test"]), hash(tuple((x[1], x[2], x[4]) for x in items[:i] if x[0] == "B")))
            if sig in self.attempted:
                continue
            self.attempted.add(sig)
            cons = [it[1] if it[0] == "A" else it[3] for it in items[:i] if it[0] == "A" or not it[5]]
            cons.append(z3.Not(items[i][3]))
            obj = z3.Sum(list(ex["runvars"].values())) if ex["runvars"] else None
            model = self.solve(cons, target, minimize=obj)
            if model is None:
                continue
            if isinstance(target[0], tuple) and target[0][0] == "ACT":
                # readable witness: prefer moderate values for the REAL inputs that feed
                # the accumulator (one extra query; the unrestricted model is the fallback)
                small = [z3.And(sy >= -100, sy <= 100) for syms in ex["insyms"].values()
                         for sy in syms.values() if z3.is_real(sy)]
                m2 = self.solve(cons + small, minimize=obj) if small else None
                model = m2 if m2 is not None else model
            used = None
            if self.keep_unrelated:
                used = _var_ids([it[3] for it in items[:i] if it[0] == "B" and not it[5]]
                                + [items[i][3]])
            child = self.rebuild(ex, model, used)
            if sum(r for _, r in child) > self.max_total_cycles:
                continue
            submit(child, 0)
        self.log.append((budget.elapsed(), self.n_branch_cov()))
        r = self.result()
        r.update(self.validate(self.validate_max))
        r["monotone"] = self.monotone
        r["mono_reasons"] = self.mono_reasons
        return r

    def validate(self, max_cycles=3_000_000):
        """Ground-truth check: replay every witness test cycle-by-cycle WITHOUT fast-forward
        and confirm it covers the branch outcome it was credited for."""
        bad, skipped, cache = [], 0, {}
        t0 = time.time()
        for b, test in self.witness.items():
            n = sum(r for _, r in test)
            if n > max_cycles or time.time() - t0 > self.validate_seconds:
                skipped += 1
                continue
            k = id(test)
            if k not in cache:
                seq = [inp for inp, r in test for _ in range(r)]
                cache[k] = self.concrete_run(seq)[0]
            if b not in cache[k]:
                bad.append(b)
        return {"validated": len(self.witness) - len(bad) - skipped,
                "validation_failures": bad, "validation_skipped": skipped}


class UnrollConcolic(SegmentConcolic):
    name = "unroll"
    compress = False
    ext_repeat = 1

    def __init__(self, prog, max_cycles=400, **kw):
        super().__init__(prog, max_segments=max_cycles, **kw)


# =====================================================================================
# STAutoTester / PLCAutoTester style concrete-state-pool search
# =====================================================================================
class StatePool(EngineBase):
    name = "statepool"
    hold_inputs = True  # strengthening over STAutoTester (which seeds each state randomly)

    def run(self):
        budget = Budget(self.seconds)
        it = self.it
        init = it.init_state()
        pool = deque([(init, [])])
        seen = {init.key(exclude=(NOW,))}
        while pool and not budget.out():
            st0, prefix = pool.popleft()
            work = [self.initial_inputs() if self.seed else it.default_inputs()]
            if self.hold_inputs and prefix:
                work.append(dict(prefix[-1]))   # tried first: keep previous cycle's inputs
            tried = set()
            while work and not budget.out():
                inp = work.pop()
                k = tuple(sorted(inp.items()))
                if k in tried:
                    continue
                tried.add(k)
                syms = {d.name: it.input_sym(d.name, "c") for d in it.inputs}
                st = st0.copy()
                rec = []
                it.cycle(st, {n: (inp[n], syms[n]) for n in inp}, rec)
                self.n_cycles += 1
                test = prefix + [inp]
                self.tests.append(test)
                self.max_depth_cycles = max(self.max_depth_cycles, len(test))
                self.note_cov([(b, o) for b, o, *_ in rec], budget, lambda: [(i, 1) for i in test])
                stc = st.concrete()
                h = stc.key(exclude=(NOW,))   # the PLC clock is not a program variable
                if h not in seen:
                    seen.add(h)
                    pool.append((stc, test))
                dom = self.input_constraints(syms)
                for i, (b, o, e, soft) in enumerate(rec):
                    if e is None or not self.worth(b, not o):
                        continue
                    cons = dom + [x[2] for x in rec[:i] if x[2] is not None and not x[3]] + [z3.Not(e)]
                    m = self.solve(cons, (b, not o))
                    if m is not None:
                        work.append({n: _mval(m, syms[n], v) for n, v in inp.items()})
        self.log.append((budget.elapsed(), self.n_branch_cov()))
        r = self.result()
        r["states_seen"] = len(seen)
        r["pool_left"] = len(pool)
        return r


# =====================================================================================
# SymPLC-style free timer outputs
# =====================================================================================
class FreeQ(EngineBase):
    """Unrolled concolic search where each timer call returns an unconstrained Q (and ET in
    [0, PT]) every cycle. A test = per-cycle inputs + per-cycle timer choices; the choices
    are dropped at replay, so claimed coverage can be unreachable in reality."""
    name = "freeq"

    def __init__(self, prog, max_cycles=400, **kw):
        super().__init__(prog, **kw)
        self.max_cycles = max_cycles
        self.claimed = {}
        self.infeasible = 0

    def execute(self, test, budget):
        it = self.it
        st = it.init_state()
        trace = []
        abs_cov = set()
        syms = []
        for c, (inp, choice) in enumerate(test):
            insym = {d.name: it.input_sym(d.name, f"c{c}") for d in it.inputs}
            qs = {t: (z3.Bool(f"q@{c}@{t}"), z3.Int(f"et@{c}@{t}")) for t in it.timer_insts}
            syms.append((insym, qs, z3.Int(f"now@{c}")))
            for con in self.input_constraints(insym):
                trace.append(("A", con))

            now_sym = z3.Int(f"now@{c}")
            trace.append(("A", now_sym >= 0))
            cur = {}

            def clock(now, c=c, choice=choice, now_sym=now_sym, cur=cur):
                return (choice.get("__CLOCK__", now[0]), now_sym)

            it.clock_hook = clock

            def hook(inst, typ, fields, c=c, choice=choice, qs=qs):
                if inst in qs:
                    q, et = choice.get(inst, (False, 0))
                    fields["Q"] = (q, qs[inst][0])
                    fields["ET"] = (et, qs[inst][1])
                    trace.append(("A", qs[inst][1] >= 0))

            rec = []
            it.cycle(st, {n: (inp[n], insym[n]) for n in inp}, rec, hook=hook)
            it.clock_hook = None
            abs_cov.update((b, o) for b, o, *_ in rec)
            trace += [("B", b, o, e, c, soft) for b, o, e, soft in rec if e is not None]
        self.n_cycles += len(test)
        self.tests.append(test)
        self.max_depth_cycles = max(self.max_depth_cycles, len(test))
        for b in abs_cov:
            self.claimed.setdefault(b, budget.elapsed())
        real_cov, _ = self.concrete_run([inp for inp, _ in test])
        if not abs_cov <= real_cov:
            self.infeasible += 1
        self.note_cov(real_cov, budget, [(inp, 1) for inp, _ in test])
        return dict(test=test, trace=trace, syms=syms)

    def run(self):
        budget = Budget(self.seconds)
        pq = RoundRobin(8, self.rng if self.seed else None)
        seen = set()
        it = self.it

        def submit(test):
            k = tuple((tuple(sorted(i.items())), tuple(sorted(c.items()))) for i, c in test)
            if k in seen:
                return
            seen.add(k)
            ex = self.execute(test, budget)
            for i, item in enumerate(ex["trace"]):
                if item[0] == "B" and self.worth(item[1], not item[2], self.claimed):
                    pq.push("neg", len(test), (ex, i))
            if len(test) < self.max_cycles:
                pq.push("ext", len(test), test + [(dict(test[-1][0]), {})])

        submit([(self.initial_inputs(), {})])
        while pq and not budget.out():
            kind, payload = pq.pop()
            if kind == "ext":
                submit(payload)
                continue
            ex, i = payload
            items = ex["trace"]
            if not self.worth(items[i][1], not items[i][2], self.claimed):
                continue
            sig = ((items[i][1], not items[i][2]), len(ex["test"]),
                   hash(tuple((x[1], x[2], x[4]) for x in items[:i] if x[0] == "B")))
            if sig in self.attempted:
                continue
            self.attempted.add(sig)
            cons = [x[1] if x[0] == "A" else x[3] for x in items[:i] if x[0] == "A" or not x[5]]
            cons.append(z3.Not(items[i][3]))
            m = self.solve(cons, (items[i][1], not items[i][2]))
            if m is None:
                continue
            child = []
            for c, (inp, choice) in enumerate(ex["test"]):
                insym, qs, nsym = ex["syms"][c]
                ninp = {n: _mval(m, insym[n], v) for n, v in inp.items()}
                nch = {t: (_mval(m, qs[t][0], choice.get(t, (False, 0))[0]),
                           _mval(m, qs[t][1], choice.get(t, (False, 0))[1])) for t in qs}
                nv = _mval(m, nsym, None)
                if nv is not None:
                    nch["__CLOCK__"] = nv
                child.append((ninp, nch))
            submit(child)
        self.log.append((budget.elapsed(), self.n_branch_cov()))
        r = self.result()

        r["infeasible_tests"] = self.infeasible
        r["claimed_but_unreal"] = sorted(b for b in set(self.claimed) - set(self.covered)
                                         if not isinstance(b[0], tuple))
        r["claimed"] = sum(1 for b in self.claimed if not isinstance(b[0], tuple))
        return r


class AccelNoLasso(SegmentConcolic):
    """Ablation: stutter compression only (no lasso acceleration, no deep-hold moves)."""
    name = "accel_nolasso"

    def __init__(self, prog, **kw):
        super().__init__(prog, **kw)
        self.lasso = False
        self.deep_hold = ()


class AccelFP(SegmentConcolic):
    """accel + mantissa-affine acceleration of REAL/LREAL accumulators."""
    name = "accel_fp"

    def __init__(self, prog, **kw):
        super().__init__(prog, **kw)
        self.float_accel = True
        self.keep_unrelated = True


ENGINES = {"accel": SegmentConcolic, "accel_nolasso": AccelNoLasso, "accel_fp": AccelFP,
           "unroll": UnrollConcolic, "statepool": StatePool, "freeq": FreeQ}
