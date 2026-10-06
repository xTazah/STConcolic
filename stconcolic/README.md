# stconcolic: timer-aware concolic testing for IEC 61131-3 Structured Text

CS264 final project. stconcolic is a concolic test generator for PLC programs that treats
**time** as something the solver reasons about. Earlier multi-cycle tools for ST (SymPLC,
STAutoTester, PLCAutoTester) either unroll scan cycles one by one or track concrete states.
stconcolic can also import real TwinCAT 3 projects and find integer-overflow bugs that only
appear after days or weeks of uptime.

## Idea

A PLC program typically waits in a state until a timer or a clock comparison fires. With a
10 ms scan cycle, a 10-minute wait takes 60,000 cycles. The cycles in between are **stutter
cycles**: the inputs are held, the path is the same and the discrete state is the same. Only
timer `ET`, the PLC clock and counters grow, and they grow *affinely*.

1. **Precise time semantics.** TON/TOF/TP, R_TRIG/F_TRIG, CTU, SR/RS are cycle-accurate and
   branch-free. The PLC clock (`TIME()`, `T_PLC_MS()`, `T_PLC_US()`) is a state variable that
   advances by `dt` every cycle and wraps around at 32 bits, just like on the PLC.
2. **Affine stutter compression (symbolic).** A test is a list of input *segments*. In each
   cycle the engine computes a signature: path, non-integer state, the per-cycle **delta** of
   every integer variable, and the discrete fields of the standard FBs. Consecutive cycles
   with the same signature are merged into a run, and the run length `L` becomes a solver
   variable. At the end of the run, integers are `v0 + (L-2)·Δ` and timers are
   `min(ET0 + (L-2)·dt, PT)`.
3. **Concrete fast-forward.** Generated tests skip stutter runs with a galloping/binary
   search, so a run of L cycles costs O(log L) executed cycles. Two safeguards keep this
   exact:
   - A convexity analysis (`monotone.py`) checks that every branch predicate holds on an
     interval of cycles. It is an abstract interpretation over the lattice
     {const, num, monotone, interval, bad}. If the check fails for a program, fast-forward is
     switched off there.
   - Skips never cross an integer wrap-around boundary; the wrapping cycle is executed
     concretely.
4. **Value summaries (MultiSE).** IF/CASE statements whose arms only assign variables are
   merged into ITE terms, and their conditions become soft constraints.
5. **Three-way run splitting.** This lets inputs change in the middle of a waiting phase.
6. **Integer semantics and overflow hunting.** Arithmetic is modular, following CODESYS /
   TwinCAT rules: 32/64-bit operations wrap inside expressions, and narrower types wrap when
   stored. In *hunting mode*, every possible overflow is turned into a solver target
   (`('OV', line:kind)`), and the run length `L` lets the solver reach overflows after
   millions or billions of cycles. Unsigned subtraction wrap is the intended
   `now - start` idiom, so it is only reported, not chased.
7. **TwinCAT 3 import** (`tools/tcimport.py`). The importer reads `.TcPOU`/`.TcDUT`/`.TcGVL`
   XML and supports:
   - enums, structs (including whole-struct assignment), aliases and GVLs
   - `AT %I*` variables, `S=`/`R=` and `EXTENDS`
   - environment inputs: globals that are read but never written (fieldbus/HMI images) are
     inferred automatically and become test inputs
   - observable outputs: VAR_OUTPUTs plus the globals the program writes

Every coverage claim is checked by **replaying the witness test cycle by cycle without
fast-forward** for seed 0, for tests of up to 400k cycles: 709 witnesses, 0 failures.

## Layout

```
stconcolic/st.lark, parser.py   ST grammar + AST (POUs, TYPE enum/struct/alias, GVLs, AT %I*, S=/R=)
stconcolic/cval.py              concolic values (Int/Real/Bool); bitwise ops via MOD or Int2BV
stconcolic/fblib.py             standard FBs: step() + advance(k)
stconcolic/interp.py            scan-cycle interpreter: user FBs, functions, structs, GVLs, clock, wrap, overflow checks
stconcolic/engines.py           accel (ours), unroll, statepool (STAutoTester-like), freeq (SymPLC-like)
stconcolic/monotone.py          convexity analysis guarding fast-forward
stconcolic/mutate.py            mutation operators ROR/LCR/AOR/NEG/CRP/SDL
tools/fetch_oscat.py            OSCAT BASIC download, timing-FB extraction, configured harnesses
tools/tcimport.py               TwinCAT 3 project import (+ --fetch for the public projects below)
bench/, bench_uptime/           hand-written programs; long-uptime overflow bugs
run_eval.py, mutation_eval.py, scale_eval.py, analysis.py, stats.py, plots.py
tests/test_semantics.py         semantics, advance(k) == k steps, fast-forward == naive replay, TwinCAT types, wrap
```

## Reproduce

```
pip install -r requirements.txt
python tests/test_semantics.py
python tools/fetch_oscat.py ; python tools/tcimport.py --fetch           # into git-ignored external/
python run_eval.py --set own    --seconds 30 --seeds 0 1 2 3 4          # resumable (--limit N)
python run_eval.py --set app    --seconds 8  --seeds 0 1 2 3 4
python run_eval.py --set tc     --seconds 30 --seeds 0 1 2 3 4
python run_eval.py --set uptime --seconds 30 --seeds 0 1 2 3 4          # overflow hunting on
python mutation_eval.py --set own ; python mutation_eval.py --set app ; python mutation_eval.py --set tc
python analysis.py --set own app tc --detail --out results/summary ; python plots.py
```

Budgets are **CPU seconds per run** (`time.process_time`, which includes z3), so parallel
jobs do not distort the comparison. Seed 0 starts from the declared default inputs; seeds 1–4
start from random inputs, use random queue tie-breaking and set the z3 `random_seed`.

## Benchmarks

| set | programs | what |
|---|---|---|
| own | 7 | hand-written machine logic: tank, star-delta, pedestrian crossing, pump alternation, conveyor, garage door, counter-only control |
| app | 41 | OSCAT BASIC timing FBs wrapped in a PROGRAM that fixes the TIME parameters to realistic values (5 s / 30 s / 2 min / 10 min) |
| tc | 4 | **real TwinCAT 3 code** from public projects: the conveyor-cell `MAIN` state machine ([virtual-industrial-automation-cell](https://github.com/fortuechip-automation/virtual-industrial-automation-cell), MIT) and three diagnostics/EPS FBs from SLAC's [lcls-twincat-general](https://github.com/pcdshub/lcls-twincat-general) (BSD) |
| uptime | 3 | long-uptime integer bugs: absolute deadline across the 49.7-day `T_PLC_MS` wrap, DINT run-time meter overflowing after 24.8 days, INT tick counter overflowing after 5.5 min |

Notes on the external sets:

- **OSCAT:** 57 of 75 timer/clock POUs are supported. The rest use strings, pointers or
  2-D arrays.
- **lcls-twincat-general:** the remaining timer POUs use strings or ADS/EPICS libraries, so
  they are not loadable.
- **Agents4PLC is not used:** only 21 of its tasks include reference code, and only one of
  those uses a timer.

## Results (5 seeds per program and engine)

| set | metric | **accel** | unroll | statepool | freeq (real) |
|---|---|---|---|---|---|
| own (7) | mean branch coverage | **94.7%** | 62.8% | 72.7% | 63.1% |
| | accel significantly better / tie / worse | | 6 / 1 / 0 | **7 / 0 / 0** | 6 / 1 / 0 |
| | mutation score (277 mutants, seed-0 suites) | **66.1%** | 31.0% | 48.0% | 32.5% |
| app (41) | mean branch coverage | **89.2%** | 73.9% | 74.5% | 73.3% |
| | accel significantly better / tie / worse | | 23 / 18 / 0 | **21 / 18 / 2** | 23 / 17 / 1 |
| | mutation score (1170 mutants) | **48.9%** | 34.0% | 39.6% | 33.5% |
| tc (4) | mean branch coverage | **97.4%** | 79.5% | 82.6% | 79.5% |
| | accel significantly better / tie / worse | | 4 / 0 / 0 | **4 / 0 / 0** | 4 / 0 / 0 |
| | mutation score (119 mutants) | **68.9%** | 40.3% | 63.0% | 40.3% |

"Significantly better / tie / worse" uses an exact two-sided Mann–Whitney U test at p < 0.05
with Vargha–Delaney Â12. Median Â12 for accel against statepool is 1.00 (own), 0.80 (app)
and 0.94 (tc). Full per-program tables are in `results/summary/tables.txt`; figures are in
`results/summary_by_set.png`, `results/coverage_over_time.png` and
`results/scaling_tank_fill.png`.

### Long-uptime bugs (5 seeds, 30 s CPU each)

| program | bug | **accel** | unroll | statepool | freeq |
|---|---|---|---|---|---|
| deadline_timeout | spurious timeout when a request lands just before the 49.7-day clock wrap | **5/5** (overflow at median 1.6 s; tests up to 2.6·10⁹ cycles) | 0/5 | 0/5 | 0/5 |
| run_hours | DINT ms meter overflows after 24.8 days of motor runtime | **5/5** (1.4 s) | 0/5 | 0/5 | 0/5 |
| idle_counter | INT tick counter overflows after 5.5 min of idling | **5/5** (<0.1 s) | 0/5 | 0/5 | 0/5 |

The baselines' deepest tests reach about 10⁴ cycles. In hunting mode accel also finds the
`nCycleCount : UDINT` wrap in the real conveyor-cell `MAIN` after 2³² cycles (497 days at
10 ms) within 0.2 s. That one is benign, but it is the same pattern that breaks code which
compares such counters.

### Other findings

- **statepool depends heavily on its initial inputs.** With the declared defaults (seed 0)
  it reaches 89.7% on own and 94.0% on tc. With random initial inputs (seeds 1–4, as in the
  STAutoTester paper) it drops to 68.4% and 79.8%. accel is stable: 94.9% vs 94.7% on own.
- **Earlier single-run numbers** (wall-clock budgets, before wrap semantics) are superseded
  by this table. They included the free-parameter OSCAT view (lib, 56 FBs), where all
  engines were within about 3 points (accel 90.8%, unroll 90.1%, statepool 88.3%). With
  free TIME parameters, the solver just picks tiny timeouts.
- **Timer scaling** (tank_fill, every timer × up to 1000; measured in the earlier
  single-run setup): accel stays at about 1 s to full coverage, while statepool times out
  from ×10 on.
- **SymPLC-style abstraction claims coverage that isn't real.** It claims more than it
  achieves on most timer programs, and on garage_door it claims more than is reachable at
  all.

## Threats and limitations

- **Baselines are re-implementations**, because SymPLC and STAutoTester are not public.
- **Benchmark choices are partly mine:** the own and uptime programs, and the TIME values in
  the OSCAT harnesses. The tc set is real but small (4 programs).
- **Budgets:** 5 seeds, CPU-time budgets of 8–30 s on a 2-core VM. Mutation scores use the
  seed-0 suites only.
- **Mutation kills are under-counted on purpose.** They are counted only at cycles both runs
  actually execute, which can under-count but never invent kills. On tank_fill, the
  fast-forward kill set equals the naive-replay kill set.
- **Lazy wrap in coverage mode.** Outside hunting mode the modulo is added to path
  constraints only where a wrap actually happened (concolic); hunting mode models it
  everywhere. This is faster but can miss wrap-dependent paths in coverage runs.
- **Not supported:** strings, pointers/references, methods/properties/interfaces, 2-D
  arrays, structured initializers. Trig functions and ROL/ROR are concretized.
- **Periodic behaviour is not accelerated.** Blinkers and once-per-second counters change
  state every period, so they are not stutters. Bugs that need many periods (e.g. an INT
  seconds counter, or 65,535 completed parts in the conveyor `MAIN`) are out of reach.
  Accelerating repeated cycle *patterns* (lassos) is the natural extension.

## Next steps

1. Periodic ("lasso") acceleration for blinkers, pulse trains and per-second counters.
2. METHOD/PROPERTY support and strings, to cover more of lcls-twincat-general and TcOpen.
3. Larger real-world corpus (industrial TwinCAT projects, if they can be shared).
4. Optional: differential concolic testing of LLM-generated ST against reference solutions.
   This needs an LLM API, which is not available in this environment.
