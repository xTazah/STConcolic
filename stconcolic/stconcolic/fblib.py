"""IEC 61131-3 standard function blocks with cycle-accurate, branch-free concolic semantics.

Time model: the PLC runs a fixed cycle time `dt` (ms). A timer's ET advances by dt per cycle
while it is running. All timer logic is expressed with ITE/MIN so it adds no path branches;
the program's own IF statements on .Q / .ET are what create branches.

Each FB type provides
    init()                -> dict field -> concolic value
    step(st, dt)          -> updates st in place (inputs already written into st)
    advance(st, k, dt)    -> st after k more cycles *under stutter* (same inputs, same path)
                             k is a concolic int (concrete, symbolic) >= 0
TIME_FIELDS lists fields that are allowed to change during a stutter run.
"""
from .cval import C, ITE, MIN, ADD, MUL, AND, OR, NOT, GE, LT, binop


def SUB(a, b):
    return binop("-", a, b)

FALSE, TRUE, ZERO = C(False), C(True), C(0)


class TON:
    """Time-based like the real runtime: ET = now - start (start latched on the rising edge),
    so several calls within one scan cycle do not advance time (found by the TwinCAT
    differential validation: lcls FB_FlutterDetection calls its TON three times per cycle)."""
    INPUTS = ("IN", "PT")
    TIME_FIELDS = ("ET",)

    @staticmethod
    def init():
        return {"IN": FALSE, "PT": ZERO, "Q": FALSE, "ET": ZERO, "_prev": FALSE, "_start": ZERO}

    @staticmethod
    def step(st, dt, now=ZERO):
        IN, PT, prev = st["IN"], st["PT"], st["_prev"]
        rise = AND(IN, NOT(prev))
        start = ITE(rise, now, st["_start"])
        new_et = ITE(IN, MIN(SUB(now, start), PT), ZERO)
        st["_start"] = start
        st["ET"] = new_et
        st["Q"] = AND(IN, GE(new_et, PT))
        st["_prev"] = IN

    @staticmethod
    def advance(st, k, dt):
        prev, PT, et = st["_prev"], st["PT"], st["ET"]
        adv = MIN(ADD(et, MUL(k, C(dt))), PT)
        st["ET"] = ITE(prev, adv, et)
        st["Q"] = AND(prev, GE(st["ET"], PT))


class TOF:
    INPUTS = ("IN", "PT")
    TIME_FIELDS = ("ET",)

    @staticmethod
    def init():
        return {"IN": FALSE, "PT": ZERO, "Q": FALSE, "ET": ZERO, "_prev": FALSE, "_start": ZERO}

    @staticmethod
    def step(st, dt, now=ZERO):
        IN, PT, prev, et, q_old = st["IN"], st["PT"], st["_prev"], st["ET"], st["Q"]
        fall = AND(NOT(IN), prev)
        start = ITE(fall, now, st["_start"])
        counting = OR(fall, q_old)
        et_off = ITE(counting, MIN(SUB(now, start), PT), et)
        q_off = AND(counting, LT(et_off, PT))
        st["_start"] = start
        st["ET"] = ITE(IN, ZERO, et_off)
        st["Q"] = ITE(IN, TRUE, q_off)
        st["_prev"] = IN

    @staticmethod
    def advance(st, k, dt):
        prev, PT, et, q = st["_prev"], st["PT"], st["ET"], st["Q"]
        running = AND(NOT(prev), q)
        adv = MIN(ADD(et, MUL(k, C(dt))), PT)
        st["ET"] = ITE(running, adv, et)
        st["Q"] = ITE(running, LT(st["ET"], PT), q)


class TP:
    INPUTS = ("IN", "PT")
    TIME_FIELDS = ("ET",)

    @staticmethod
    def init():
        return {"IN": FALSE, "PT": ZERO, "Q": FALSE, "ET": ZERO, "_prev": FALSE, "_start": ZERO}

    @staticmethod
    def step(st, dt, now=ZERO):
        IN, PT, prev, et, q_old = st["IN"], st["PT"], st["_prev"], st["ET"], st["Q"]
        rise = AND(IN, NOT(prev))
        start = ITE(AND(NOT(q_old), rise), now, st["_start"])
        et_run = MIN(SUB(now, start), PT)
        st["_start"] = start
        st["ET"] = ITE(q_old, et_run, ITE(rise, ZERO, ITE(IN, et, ZERO)))
        st["Q"] = ITE(q_old, LT(et_run, PT), ITE(rise, LT(ZERO, PT), FALSE))
        st["_prev"] = IN

    @staticmethod
    def advance(st, k, dt):
        PT, et, q = st["PT"], st["ET"], st["Q"]
        adv = MIN(ADD(et, MUL(k, C(dt))), PT)
        st["ET"] = ITE(q, adv, et)
        st["Q"] = ITE(q, LT(st["ET"], PT), q)


class R_TRIG:
    INPUTS = ("CLK",)
    TIME_FIELDS = ()

    @staticmethod
    def init():
        return {"CLK": FALSE, "Q": FALSE, "_m": FALSE}

    @staticmethod
    def step(st, dt, now=None):
        st["Q"] = AND(st["CLK"], NOT(st["_m"]))
        st["_m"] = st["CLK"]

    @staticmethod
    def advance(st, k, dt):
        pass


class F_TRIG:
    INPUTS = ("CLK",)
    TIME_FIELDS = ()

    @staticmethod
    def init():
        return {"CLK": FALSE, "Q": FALSE, "_m": FALSE}

    @staticmethod
    def step(st, dt, now=None):
        st["Q"] = AND(NOT(st["CLK"]), st["_m"])
        st["_m"] = st["CLK"]

    @staticmethod
    def advance(st, k, dt):
        pass


class CTU:
    INPUTS = ("CU", "RESET", "PV")
    TIME_FIELDS = ()

    @staticmethod
    def init():
        return {"CU": FALSE, "RESET": FALSE, "PV": ZERO, "Q": FALSE, "CV": ZERO, "_prev": FALSE}

    @staticmethod
    def step(st, dt, now=None):
        rise = AND(st["CU"], NOT(st["_prev"]))
        cv = ITE(st["RESET"], ZERO, ITE(rise, ADD(st["CV"], C(1)), st["CV"]))
        st["CV"] = cv
        st["Q"] = GE(cv, st["PV"])
        st["_prev"] = st["CU"]

    @staticmethod
    def advance(st, k, dt):
        pass


class SR:
    INPUTS = ("SET1", "RESET")
    TIME_FIELDS = ()

    @staticmethod
    def init():
        return {"SET1": FALSE, "RESET": FALSE, "Q1": FALSE}

    @staticmethod
    def step(st, dt, now=None):
        st["Q1"] = OR(st["SET1"], AND(st["Q1"], NOT(st["RESET"])))

    @staticmethod
    def advance(st, k, dt):
        pass


class RS:
    INPUTS = ("SET", "RESET1")
    TIME_FIELDS = ()

    @staticmethod
    def init():
        return {"SET": FALSE, "RESET1": FALSE, "Q1": FALSE}

    @staticmethod
    def step(st, dt, now=None):
        st["Q1"] = AND(NOT(st["RESET1"]), OR(st["SET"], st["Q1"]))

    @staticmethod
    def advance(st, k, dt):
        pass


FB_TYPES = {c.__name__: c for c in (TON, TOF, TP, R_TRIG, F_TRIG, CTU, SR, RS)}
TIMER_TYPES = ("TON", "TOF", "TP")
