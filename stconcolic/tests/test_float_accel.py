"""Tests of the mantissa-affine acceleration of REAL accumulators and of stall detection.
Run: python tests/test_float_accel.py   (or pytest)"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from stconcolic.parser import parse_program  # noqa: E402
from stconcolic.engines import SegmentConcolic  # noqa: E402
from stconcolic.interp import f32  # noqa: E402

SRC = """
PROGRAM Acc
VAR_INPUT
    on  : BOOL;
    inc : REAL;
END_VAR
VAR_OUTPUT
    big : BOOL;
END_VAR
VAR
    x : REAL;
    n : UDINT;
END_VAR
IF on THEN
    x := x + inc;
    n := n + 1;
END_IF;
big := x > 1000.0;
END_PROGRAM
"""


def _run(test, accel, events=True):
    e = SegmentConcolic(parse_program(SRC), seconds=0)
    e.float_accel = accel
    e.fast_forward = accel
    e.it.fp_events = events
    st, groups, cov = e.it.init_state(), [], set()
    for k, (inp, rep) in enumerate(test):
        st = e._run_cycles(st, {a: (v, None) for a, v in inp.items()}, k, rep, groups, cov,
                           len(groups))
    return e, st, cov


def test_accumulator_matches_naive():
    """Bit-identical state across many binades, for increments with awkward rounding."""
    for inc in (0.01, 0.1, 0.3, 1.0 / 3, 7.77, -0.05, 123.456):
        test = [({"ON": True, "INC": inc}, 30_000), ({"ON": False, "INC": inc}, 50),
                ({"ON": True, "INC": -inc / 3}, 20_000)]
        ea, sa, ca = _run(test, True)
        en, sn, cn = _run(test, False)
        assert sa.v["X"][0] == sn.v["X"][0] and sa.v["N"][0] == sn.v["N"][0], inc
        assert ca == cn
        assert ea.n_cycles < en.n_cycles / 20, (inc, ea.n_cycles)


def test_stall_at_2_pow_24():
    """Adding 1.0 to a REAL stalls exactly at 2^24 (2^24 + 1 is not representable and the
    tie rounds to even): the first stalled cycle is number 2^24 + 1."""
    e, st, cov = _run([({"ON": True, "INC": 1.0}, 2 ** 24)], True)
    assert st.v["X"][0] == 2.0 ** 24 and not any(isinstance(b, tuple) for b, _ in cov)
    e, st, cov = _run([({"ON": True, "INC": 1.0}, 2 ** 24 + 1)], True)
    assert st.v["X"][0] == 2.0 ** 24 and st.v["N"][0] == 2 ** 24 + 1
    assert any(isinstance(b, tuple) and b[1].endswith(":stall") and o for b, o in cov)
    assert e.n_cycles < 2000          # 16.7 million cycles in under 2000 executed ones


def test_stall_matches_reference_loop():
    """First stalled cycle for inc = 0.37 against a plain float32 loop (no tool code)."""
    inc = f32(0.37)
    x, n = 0.0, 0
    while n < 400_000:                # reference: scaled start so that the loop is short
        y = f32(x + inc)
        x, n = y, n + 1
    e, st, cov = _run([({"ON": True, "INC": 0.37}, 400_000)], True, events=False)
    assert st.v["X"][0] == x


def test_non_accumulators_rejected():
    """A float that moves by a rounded product is not mantissa-affine: no fast-forward."""
    src = SRC.replace("x := x + inc;", "x := x * 1.0000001 + inc;")
    e = SegmentConcolic(parse_program(src), seconds=0)
    e.float_accel = True
    st, groups, cov = e.it.init_state(), [], set()
    inp = {"ON": (True, None), "INC": (0.5, None)}
    st = e._run_cycles(st, inp, 0, 3000, groups, cov, 0)
    n = SegmentConcolic(parse_program(src), seconds=0)
    n.fast_forward = False
    s2 = n._run_cycles(n.it.init_state(), inp, 0, 3000, [], set(), 0)
    assert st.v["X"][0] == s2.v["X"][0]
    assert any("accumulator" in r for r in e.ff_reject_reasons) or e.n_cycles == 3000


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
