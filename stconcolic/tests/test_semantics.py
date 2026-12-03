"""Sanity tests: timer semantics, advance() == repeated step() under stutter, parser.
Run: python tests/test_semantics.py   (or pytest)"""
import os
import random
import sys

import z3

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from stconcolic.fblib import TON, TOF, TP  # noqa: E402
from stconcolic.parser import parse_program, parse_time_literal  # noqa: E402
from stconcolic.interp import Interp  # noqa: E402

DT = 10


def run_fb(fb, ins, pt):
    st = fb.init()
    out = []
    for c, x in enumerate(ins):
        st["IN"], st["PT"] = (x, None), (pt, None)
        fb.step(st, DT, ((c + 1) * DT, None))
        out.append((st["Q"][0], st["ET"][0]))
    return out


def test_time_literals():
    assert parse_time_literal("T#1m30s") == 90_000
    assert parse_time_literal("TIME#500ms") == 500
    assert parse_time_literal("t#1.5s") == 1500
    assert parse_time_literal("T#2h") == 7_200_000


def test_ton():
    out = run_fb(TON, [True] * 12, 100)
    # rising edge cycle: ET=0; Q after PT/DT further cycles
    assert out[0] == (False, 0)
    assert out[9] == (False, 90)
    assert out[10] == (True, 100)
    assert out[11] == (True, 100)
    out = run_fb(TON, [True] * 5 + [False] + [True] * 3, 100)
    assert out[5] == (False, 0) and out[6] == (False, 0)


def test_tof():
    out = run_fb(TOF, [False, True, True] + [False] * 12, 100)
    assert out[0] == (False, 0)
    assert out[1] == (True, 0)
    assert out[3] == (True, 0)        # falling edge: start off-delay
    assert out[12] == (True, 90)
    assert out[13] == (False, 100)
    assert out[14] == (False, 100)


def test_tp():
    out = run_fb(TP, [True] * 3 + [False] * 10 + [True], 50)
    assert out[0] == (True, 0)
    assert out[4] == (True, 40)
    assert out[5] == (False, 50)
    assert out[13] == (True, 0)       # new pulse on next rising edge


def test_advance_matches_steps():
    rnd = random.Random(1)
    for fb in (TON, TOF, TP):
        for _ in range(300):
            pt = rnd.choice([0, 10, 50, 120, 1000])
            pre = [rnd.random() < 0.5 for _ in range(rnd.randint(1, 30))]
            hold = pre[-1]
            k = rnd.randint(0, 200)
            st = fb.init()
            now = 0
            for x in pre:
                now += DT
                st["IN"], st["PT"] = (x, None), (pt, None)
                fb.step(st, DT, (now, None))
            # reference: k + 1 more steps with constant input
            ref = dict(st)
            n2 = now
            for _ in range(k + 1):
                n2 += DT
                ref["IN"], ref["PT"] = (hold, None), (pt, None)
                fb.step(ref, DT, (n2, None))
            # accelerated: advance(k), then the (k+1)-th cycle at the advanced clock
            acc = dict(st)
            acc["IN"], acc["PT"] = (hold, None), (pt, None)
            fb.advance(acc, (k, None), DT)
            fb.step(acc, DT, (now + (k + 1) * DT, None))
            assert (acc["Q"][0], acc["ET"][0]) == (ref["Q"][0], ref["ET"][0]), (fb.__name__, pt, pre, k)


def test_symbolic_advance():
    """advance with a symbolic k: solver finds the exact cycle count where TON fires."""
    st = TON.init()
    st["IN"], st["PT"] = (True, None), (30_000, None)
    TON.step(st, DT, (DT, None))
    k = z3.Int("k")
    TON.advance(st, (0, k), DT)
    s = z3.Optimize()
    s.add(k >= 0, st["Q"][1])
    s.minimize(k)
    assert s.check() == z3.sat
    assert s.model()[k].as_long() == 3000


def test_interp_case_and_if():
    src = """
    PROGRAM P
    VAR_INPUT x : INT; END_VAR
    VAR s : INT := 0; t : TON; END_VAR
    t(IN := s = 1, PT := T#50ms);
    CASE s OF
    0: IF x > 5 THEN s := 1; END_IF;
    1: IF t.Q THEN s := 2; END_IF;
    END_CASE;
    END_PROGRAM
    """
    p = parse_program(src)
    it = Interp(p, DT)
    st = it.init_state()
    for i in range(10):
        it.cycle(st, {"X": (9, None)}, [])
    assert st.v["S"][0] == 2


def test_user_fb_function_clock_bits():
    src = """
    FUNCTION TWICE : INT
    VAR_INPUT a : INT; END_VAR
    TWICE := a * 2;
    END_FUNCTION
    FUNCTION_BLOCK DELAY
    VAR_INPUT in : BOOL; pt : TIME; END_VAR
    VAR_OUTPUT q : BOOL; END_VAR
    VAR start : TIME; edge : BOOL; END_VAR
    IF in AND NOT edge THEN start := T_PLC_MS(); END_IF;
    q := in AND (T_PLC_MS() - start >= pt);
    edge := in;
    END_FUNCTION_BLOCK
    PROGRAM P
    VAR_INPUT x : BOOL; w : WORD; END_VAR
    VAR_OUTPUT y : BOOL; z : INT; b : BOOL; END_VAR
    VAR d : DELAY; END_VAR
    d(in := x, pt := T#100ms);
    y := d.q;
    z := TWICE(21);
    b := w.3;
    END_PROGRAM
    """
    p = parse_program(src)
    it = Interp(p, DT)
    st = it.init_state()
    qs = []
    for i in range(15):
        it.cycle(st, {"X": (True, None), "W": (8, None)}, [])
        qs.append(st.v["Y"][0])
    assert qs.index(True) == 10          # 100 ms after the rising edge at 10 ms cycles
    assert st.v["Z"][0] == 42 and st.v["B"][0] is True


def test_monotone_check():
    from stconcolic.monotone import check
    ok = parse_program("""PROGRAM P VAR_INPUT x : BOOL; END_VAR VAR t : TON; c : BOOL; END_VAR
        t(IN := x, PT := T#1s); IF t.ET > T#200ms AND x THEN c := TRUE; END_IF; END_PROGRAM""")
    bad = parse_program("""PROGRAM P VAR_INPUT x : BOOL; END_VAR VAR t : TON; c : BOOL; END_VAR
        t(IN := x, PT := T#1s); IF t.ET MOD 100 < 50 THEN c := TRUE; END_IF; END_PROGRAM""")
    assert check(ok)[0] and not check(bad)[0]


def test_fast_forward_matches_naive():
    """Accelerated execution covers exactly what naive cycle-by-cycle execution covers."""
    from stconcolic.engines import SegmentConcolic, Budget
    p = parse_program(open(os.path.join(os.path.dirname(__file__), "..", "bench",
                                        "tank_fill.st")).read())
    test = [({"START": True, "STOP": False, "LEVEL": 950}, 2),
            ({"START": False, "STOP": False, "LEVEL": 960}, 3500),
            ({"START": False, "STOP": False, "LEVEL": 10}, 2500)]
    e = SegmentConcolic(p, seconds=10)
    e.execute(test, Budget(10))
    executed = e.n_cycles
    naive, _ = e.concrete_run([i for i, r in test for _ in range(r)])
    assert set(e.covered) == naive
    assert executed < 1000            # 6002 cycles executed in far fewer steps


def test_mutants_generated():
    from stconcolic.mutate import mutants
    p = parse_program(open(os.path.join(os.path.dirname(__file__), "..", "bench",
                                        "tank_fill.st")).read())
    ms = mutants(p, limit=20)
    assert len(ms) == 20 and len({op for op, _ in ms}) >= 3


def test_twincat_types_gvl_wrap():
    src = """
    TYPE E_Mode : (Off := 0, Auto := 5, Manual) INT; END_TYPE
    TYPE ST_Cfg : STRUCT limit : INT := 3; mode : E_Mode; END_STRUCT END_TYPE
    GLOBAL_LIST GVL_IO
    VAR_GLOBAL
        wIn  : WORD;          (* never written by the program -> environment input *)
        nOut : INT;
    END_VAR
    END_GLOBAL_LIST
    PROGRAM MAIN
    VAR cfg, cfg2 : ST_Cfg; cnt : INT := 32766; u : UINT; bAlarm : BOOL; END_VAR
    cfg.mode := E_Mode.Manual;
    cfg2 := cfg;
    CASE cfg2.mode OF
    @E_Mode.Manual: GVL_IO.nOut := cfg2.limit;
    END_CASE;
    cnt := cnt + 1;               (* INT wraps to -32768 on the 2nd cycle *)
    u := 0 - 1;                   (* UINT wraps to 65535 *)
    bAlarm S= wIn.2;
    END_PROGRAM
    """
    p = parse_program(src)
    it = Interp(p, DT)
    assert [d.name for d in it.inputs] == ["GVL_IO.WIN"]
    st = it.init_state()
    it.cycle(st, {"GVL_IO.WIN": (0, None)}, [])
    assert st.v["CFG2.MODE"][0] == 6 and st.v["GVL_IO.NOUT"][0] == 3
    assert st.v["CNT"][0] == 32767 and st.v["U"][0] == 65535 and st.v["BALARM"][0] is False
    rec = []
    it.cycle(st, {"GVL_IO.WIN": (4, None)}, rec)
    assert st.v["CNT"][0] == -32768 and st.v["BALARM"][0] is True
    assert any(isinstance(b, tuple) and b[0] == "OV" and o for b, o, *_ in rec)


def test_ff_store_rates():
    """Fast-forward must not extrapolate an accumulator fed by a value whose increments are
    not constant (here a one-off pulse built from LIMIT): the probe at the end sees the
    original increments again. Found while making the exactness proof precise."""
    from stconcolic.engines import SegmentConcolic
    src = """
PROGRAM P
VAR_INPUT go : BOOL; END_VAR
VAR_OUTPUT acc : DINT; END_VAR
VAR cnt : DINT; y : DINT; END_VAR
IF go THEN cnt := cnt + 1; END_IF;
y := LIMIT(0, cnt - 49, 1) - LIMIT(0, cnt - 59, 1);
acc := acc + y;
END_PROGRAM
"""
    out = []
    for ff in (True, False):
        e = SegmentConcolic(parse_program(src), seconds=0)
        e.fast_forward = ff
        st = e._run_cycles(e.it.init_state(), {"GO": (True, None)}, 0, 1000, [], set(), 0)
        out.append(st.v["ACC"][0])
    assert out == [10, 10], out


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
