# stconcolic: timer-aware concolic testing for IEC 61131-3 Structured Text

CS264 final project. stconcolic is a concolic test generator for PLC programs that treats
**time** as something the solver reasons about. Earlier multi-cycle tools for ST (SymPLC,
STAutoTester, PLCAutoTester) either unroll scan cycles one by one or track concrete states.

It also:

- imports real TwinCAT 3 projects,
- finds integer-overflow bugs that only appear after days or weeks of uptime,
- compares against a real fuzzer (AFL),
- is validated cycle by cycle against a **real TwinCAT 3 runtime**.

## Idea

A PLC program typically waits in a state until a timer or a clock comparison fires. With a
10 ms scan cycle, a 10-minute wait takes 60,000 cycles. The cycles in between are **stutter
cycles**: the inputs are held, the path is the same and the discrete state is the same. Only
timer `ET`, the PLC clock and counters grow, and they grow *affinely*.

1. **Precise time semantics.**
   - The standard FBs are time-based, as on the runtime. A timer's elapsed time is
     `ET = now - start`, with `start` latched on the triggering edge, so several calls in the
     same cycle do not advance the timer.
   - The PLC clock (`TIME()`, `T_PLC_MS()`, `T_PLC_US()`) advances by `dt` every cycle and
     wraps at 32 bits.
2. **Affine stutter compression (symbolic).** A test is a list of input *segments*.
   - In each cycle the engine computes a signature: path, non-integer state, the per-cycle
     delta of every integer variable, and the discrete fields of the standard FBs.
   - Consecutive cycles with the same signature are merged into a run, and the run length
     `L` becomes a solver variable.
3. **Lasso (periodic) acceleration.** Blinkers, sampling FBs and pulse trains are not
   stutters: their state changes every period. Here a repeating block of cycles is detected
   instead, and the period count `K` becomes a solver variable.
   - The block must repeat with the same signatures and lengths, and the state must change by
     the same integer delta `D` each period.
   - Concretely, whole periods are skipped (state `S + (J-1)·D`), validated by probing one
     period, using gallop + binary search.
   - Symbolically, counters advance by `K·D`, so a condition like `cnt = length-1` becomes
     `cnt0 + K = 7` for the solver.
4. **Concrete fast-forward with soundness guards.** Runs and periods of length L cost
   O(log L) executed cycles. Two safeguards keep this exact:
   - A convexity analysis (`monotone.py`, an abstract interpretation) checks that every
     branch predicate holds on an interval of cycles. If not, fast-forward is off for that
     program.
   - Skips never cross an integer wrap-around boundary.
5. **Value summaries (MultiSE), run splitting and deep-hold moves.** These search
   heuristics let inputs change in the middle of a waiting phase, and let tests reach
   behaviour that only appears after long holds.
6. **Integer semantics and overflow hunting.**
   - Arithmetic is modular, following CODESYS/TwinCAT rules.
   - In *hunting mode*, every possible overflow is a solver target, and `L`/`K` let the
     solver reach overflows after billions of cycles.
7. **TwinCAT 3 import** (`tools/tcimport.py`): `.TcPOU`/`.TcDUT`/`.TcGVL`; enums, structs,
   GVLs, `AT %I*`, `S=`/`R=`, `EXTENDS`; environment-input inference.
8. **C backend** (`stconcolic/cgen.py`) with the same semantics, used to run AFL. It is
   checked against the interpreter on random inputs for all 55 programs.

## Validation on a real TwinCAT 3 runtime

`tools/tcexport.py` generates a TwinCAT PLC project with these parts:

- every unit under test, as an FB;
- one driver per unit, which replays a test one segment row per PLC cycle and logs every
  observable output in every cycle;
- state reset between tests (pristine-instance `MEMCPY` plus GVL snapshots);
- clock functions relative to the test start.

`tools/tc_validate.py` (pyads, Windows) replays the generated tests on the user-mode runtime.
`tools/tc_compare.py` then compares the outputs with the interpreter cycle by cycle. See
`validation_README.md`.

**First run (133 of 309 tests): 125 exact (94%).** The comparison found:

- **a real modelling bug:** my TON advanced once per *call*, so `FB_FlutterDetection`
  (which calls its TON three times per cycle) fired one cycle early. The timers are now
  time-based, and those tests match exactly;
- **a harness artifact:** absolute-clock values in `FILTER_W`, `FT_PROFILE` and
  `deadline_timeout`. The clock is now relative to the test start. The rerun of the 217
  clock-dependent tests is pending.

## Benchmarks

| set | programs | what |
|---|---|---|
| own | 7 | hand-written machine logic (tank, star-delta, pedestrian crossing, pumps, conveyor, garage door, counter) |
| app | 41 | OSCAT BASIC timing FBs with TIME parameters fixed to realistic values (5 s … 10 min) |
| tc | 4 | real TwinCAT 3 code: conveyor-cell `MAIN` ([virtual-industrial-automation-cell](https://github.com/fortuechip-automation/virtual-industrial-automation-cell), MIT) and 3 FBs of SLAC's [lcls-twincat-general](https://github.com/pcdshub/lcls-twincat-general) (BSD) |
| uptime | 3 | long-uptime integer bugs: deadline across the 49.7-day clock wrap, DINT run-time meter (24.8 days), INT tick counter (5.5 min) |

## Engines compared

- **accel (ours)**: everything described above.
- **accel_nolasso**: ablation without lasso acceleration and deep-hold moves.
- **unroll**: classic multi-cycle concolic testing.
- **statepool**: re-implementation of STAutoTester/PLCAutoTester.
- **freeq**: SymPLC-style free timer outputs.
- **AFL** (google/AFL 2.57b, *a real tool*), on the C translation, with two input encodings:
  - **afl_cyc**: one record per cycle;
  - **afl_seg**: inputs plus a 32-bit repeat count, i.e. the same expressiveness as our
    segments.

  AFL's queue is replayed in the interpreter, so coverage is measured identically for all
  engines.

## Results (5 seeds, CPU-time budgets: own/tc/uptime 30 s, app 8 s)

Significance: exact two-sided Mann–Whitney U test (p < 0.05) with Vargha–Delaney Â12.
"Significantly better / tie / worse" means accel compared with that engine. Full tables are
in `results/summary/tables.txt`; the figure is `results/summary_by_set.png`.

| set | metric | **accel** | unroll | statepool | freeq | afl_seg | afl_cyc |
|---|---|---|---|---|---|---|---|
| own (7) | mean branch coverage | **94.4%** | 62.8% | 65.4% | 63.2% | 76.9% | 62.2% |
| | accel significantly better / tie / worse | | 6/1/0 | 7/0/0 | 6/1/0 | 7/0/0 | 7/0/0 |
| | mutation score (277 mutants) | **65.7%** | 31.0% | 39.0% | 32.5% | 44.0% | 29.2% |
| app (41) | mean branch coverage | **89.6%** | 73.9% | 74.3% | 73.4% | 68.7% | 68.7% |
| | accel significantly better / tie / worse | | 23/18/0 | 22/18/1 | 23/17/1 | 15/23/3 | 24/16/1 |
| | mutation score (1170 mutants) | **51.0%** | 33.6% | 38.3% | 33.7% | 37.5% | 46.3% |
| tc (4) | mean branch coverage | **95.2%** | 79.5% | 82.6% | 79.5% | 77.1% | 79.8% |
| | accel significantly better / tie / worse | | 3/1/0 | 3/1/0 | 3/1/0 | 2/2/0 | 4/0/0 |
| | mutation score (119 mutants) | **66.4%** | 40.3% | 62.2% | 40.3% | 47.1% | 42.0% |

Ground-truth replay (cycle by cycle, no acceleration) of every accel witness: 698 validated,
0 failures. Results from before the semantic fixes below are kept in `results/raw_v1`; the
headline numbers barely moved.

### Long-uptime bugs

Seeds (out of 5) whose tests reach the bug branch on replay:

| program | **accel** | afl_seg | others |
|---|---|---|---|
| deadline_timeout (49.7-day wrap) | **5/5**, overflow found at median 0.1 s, tests up to 4.3·10⁸ cycles | 0/5 | 0/5 |
| run_hours (24.8 days) | **5/5** (<0.1 s) | 0/5 | 0/5 |
| idle_counter (5.5 min) | **5/5** (<0.1 s) | 5/5 | 0/5 |

The fuzzer with repeat counts reaches minute-scale bugs, but its executions are capped at
10⁶ cycles, so it cannot reach day-scale ones.

### Bug hunt on real code (`tools/bug_hunt.py`, results in `results/bughunt/`)

Every integer overflow, division by zero and out-of-bounds index is a solver target.
Witnesses are shrunk to the shortest prefix and re-confirmed (naively up to 3·10⁵ cycles,
accelerated beyond). 30 events in 19 programs (app/lib/tc):

- **Uptime-dependent (the interesting class):**
  - OSCAT `CLK_PULSE`: the INT pulse counter `CNT` overflows after 32,767 pulses — 273 h
    with the app harness, 9.1 h with `PT := T#1s, N := 0`. `CNT` turns negative; a latent
    bug in N = 0 (endless) mode.
  - TwinCAT `conveyor_cell` `nCycleCount` (UDINT) wraps after 497 days: a diagnostic
    counter, benign.
  - `FT_RMP`, `GEN_PULSE`, `GEN_SQ`, `GEN_SQR`: DWORD millisecond timestamps wrap after
    49.7 days. They are only used in differences, so this is intended modular arithmetic.
- **Input-induced:** conversions such as `REAL_TO_INT`/`REAL_TO_DWORD` of out-of-range
  REAL values (`FLOW_METER`, `FT_PROFILE`, `GEN_SQR`, `FILTER_*`, `DT_SIMU`), and VAR_IN_OUT
  counters initialised near their maximum (`ONTIME`).

### REAL accumulator stalls (`accel_fp`, `tools/bug_hunt.py --fp`; 2026-11-17)

A REAL accumulator `x := x + c` stops changing once `c` is below half an ulp of `x`:
after 2^24–2^25 additions, i.e. 47–93 h at a 10 ms cycle. Inside one binade a float is an
integer multiple of its ulp, so the accumulator is exactly affine on its mantissa and is
fast-forwarded like an integer counter, with a *binade cap* next to the wrap cap
(`float_accel`; accumulator-form check in `rates.py`). Stalls are recorded as
`('OV', 'line:stall')`, inexact INT→REAL conversions as `'line:inexact'` (`fp_events`).
The solver aims at "the increment is nonzero" (`('ACT', line)`), then the engine holds
those inputs for 2^27 cycles (`stall_holds`).

- Sets: `fp` (`bench_fp/`, 3 programs) and `num` (`tools/fetch_oscat_num.py`, 21 OSCAT
  integrators, controllers and meters, including `FT_INT2` and `METER`).
- Checks: `tools/ff_check.py --float-accel`, `tests/test_float_accel.py`,
  `tools/c_confirm.py` (naive replay of the witnesses in compiled C),
  `tools/naive_long.py`, `tools/tc_stall_export.py` + `tools/tc_stall_check.py` (TwinCAT).
- Everything in one command: `python tools/run_fp.py --afl --long --jobs 6`.
- Status and numbers: `NEXT_STEPS.md`, step 0. Sandbox results so far: stalls in
  `INTEGRATE`, `FT_INT` and the three fp programs, each found in < 0.1 s and confirmed in C.

### Soundness of the acceleration

Fast-forward and lasso skipping only check the end point of a run. Each run is therefore
checked by a run-specific convexity analysis (`stconcolic/rates.py`):

- Each stored integer evolves with its observed per-step rate, so counters are seen and
  same-rate differences such as `T_PLC_MS() - last` are known to be constant.
- Branches not taken on the run's path are pruned.
- Every branch, loop and CASE condition must be monotone in the step index; `=` and
  conjunctions of opposite monotone conditions are rejected.

`tools/ff_check.py` checks the acceleration differentially against naive execution on
random multi-segment tests (state at every segment end, plus covered branches). Result:
0 mismatches on own, app, lib, tc and uptime.

Before these fixes, the check (and the bug hunt) exposed two real bugs in the tool:

- a purely static check that missed counters (`FT_TN16` indexed `X[18]`);
- inputs written by the program persisting across cycles. TwinCAT re-applies inputs every
  cycle; the interpreter and the C backend are now fixed.

### Ablation and observations

- **Lasso + deep-hold is neutral on coverage within these budgets.**
  - app: 2 significantly better (`FT_TN8`, `SEQUENCE_8`), 39 ties;
  - own and tc: all ties, although nolasso is marginally higher on garage_door,
    ped_crossing and conveyor_cell.
  - It speeds up overflow discovery on periodic code (CLK_PULSE: 4·10⁶ cycles in 0.05 s).
- **Remaining losses against afl_seg** (`FT_TN16`, `FT_TN64`, `GEN_RMP`):
  - The FT_TN delay lines need 16/64 sampling periods with a moving array index and an
    equality test on the index. The sound check refuses to skip these periods, so the
    search must solve for the run lengths.
  - Random long holds just hit them.
  - Seeding concolic search with random long holds (a hybrid) is the obvious next step.
- **SymPLC-style abstraction claims coverage that isn't real.** It claims more than it
  achieves on most timer programs.

## Layout

```
stconcolic/   parser (st.lark, parser.py), cval.py, fblib.py, interp.py, engines.py,
              monotone.py, rates.py, mutate.py, cgen.py (C backend)
tools/        fetch_oscat.py, tcimport.py, tcexport.py, tc_validate.py, tc_compare.py,
              afl_eval.py, cgen_check.py, ff_check.py, bug_hunt.py, run_all.py (RUN_LOCAL.md)
bench/, bench_uptime/
run_eval.py, mutation_eval.py, scale_eval.py, analysis.py, stats.py, plots.py
tests/test_semantics.py
```

## Reproduce

```
pip install -r requirements.txt ; python tests/test_semantics.py
python tools/fetch_oscat.py ; python tools/tcimport.py --fetch
python run_eval.py --set own --seconds 30 --seeds 0 1 2 3 4          # also app (8 s), tc, uptime
python tools/afl_eval.py --set own --seconds 30 --seeds 0 1 2 3 4    # AFL baseline (AFL_DIR)
python mutation_eval.py --set own ; python analysis.py --set own app tc --detail --out results/summary
python tools/cgen_check.py                                           # C backend == interpreter
python tools/tcexport.py   # + validation_README.md for the TwinCAT runtime validation
```

## Threats and limitations

- **Baselines:** statepool and freeq are re-implementations. AFL is real, but it runs on my
  C translation (which is checked against the interpreter), not on MatIEC output. ESBMC and
  CBMC binaries could not be downloaded in the build environment.
- **Benchmarks:** the own and uptime programs are mine; the tc set is small (4 programs).
- **Budgets:** CPU budgets of 8–30 s on a 2-core VM. Mutation scores use the seed-0 suites,
  and at most 30k executed cycles per test run.
- **Not supported:** strings, pointers/references, methods/properties/interfaces, 2-D
  arrays. Trig functions and ROL/ROR are concretized.

## Next steps

1. Finish the runtime validation (rerun the clock-dependent tests) and report the final
   exact-match rate.
2. Hybrid search: seed the concolic search with random long holds, to close the remaining
   gap on REAL-arithmetic ramp FBs.
3. ESBMC/CBMC on the C backend (e.g. on the Windows machine) as a model-checking baseline.
4. METHOD/PROPERTY support and strings for larger TwinCAT code bases; an industrial case
   study.
