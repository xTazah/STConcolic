# stconcolic: timer-aware concolic testing for IEC 61131-3 Structured Text

CS264 final project. stconcolic is a concolic test generator for PLC programs that treats
**time** as something the solver reasons about. Earlier multi-cycle tools for ST (SymPLC,
STAutoTester, PLCAutoTester) either unroll scan cycles one by one or track concrete states.

## Idea

A PLC program typically waits in a state until a timer or a clock comparison fires. With a
10 ms scan cycle, a 10-minute wait takes 60,000 cycles. The cycles in between are **stutter
cycles**: the inputs are held, the path is the same and the discrete state is the same. Only
timer `ET`, the PLC clock and counters grow, and they grow *affinely*.

1. **Precise time semantics.** TON/TOF/TP, R_TRIG/F_TRIG, CTU, SR/RS are cycle-accurate and
   branch-free (`fblib.py`). The PLC clock (`TIME()`, `T_PLC_MS()`, `T_PLC_US()`) is a state
   variable that advances by `dt` every cycle. This matters because OSCAT measures time with
   the clock, not with TON.
2. **Affine stutter compression (symbolic).** A test is a list of input *segments*. In each
   cycle the engine computes a signature: path, non-integer state, the per-cycle **delta** of
   every integer variable, and the discrete fields of the standard FBs. Consecutive cycles
   with the same signature are merged into a run, and the run length `L` becomes a solver
   variable. At the end of the run, integers are `v0 + (L-2)·Δ` and timers are
   `min(ET0 + (L-2)·dt, PT)`. Flipping `t.Q` or `tx - last >= PT` makes the solver choose how
   long to wait.
3. **Concrete fast-forward.** Generated tests skip stutter runs with a galloping/binary
   search, so a run of L cycles costs O(log L) executed cycles. The skip is sound when every
   branch predicate holds on an *interval* of cycles. A static analysis (`monotone.py`,
   described next) proves that, or switches fast-forward off for the program.
4. **Convexity analysis.** An abstract interpretation over a small lattice
   {const, num, monotone, interval, bad} runs across user FBs. It flags `MOD`, `<>`, OR/NOT of
   time predicates, bit operations, products of time values, and so on. 8 of 41 OSCAT
   applications are flagged; fast-forward is then disabled for them and symbolic compression
   stays on.
5. **Value summaries (MultiSE).** IF/CASE statements whose arms only assign variables are
   merged into ITE terms. Their conditions become "soft" constraints that can still be
   negated. This turns implicit flows like `IF edge THEN request := TRUE` into data the
   solver can see.
6. **Run splitting.** Runs in tests that found new coverage are split three ways, so inputs
   can change *in the middle* of a waiting phase. Example: releasing and then re-pressing a
   button while a light is flashing. The split points are symbolic as well.

Every coverage claim is checked by **replaying the witness test cycle by cycle without
fast-forward**. Across all runs there were 0 validation failures.

## Layout

```
stconcolic/st.lark       ST grammar: PROGRAM/FUNCTION_BLOCK/FUNCTION, arrays, bit access, loops, typed literals
stconcolic/parser.py     AST (case-insensitive names, branch ids, regions, POU library)
stconcolic/cval.py       concolic values; Int/Real/Bool; bit ops and trig are concretized
stconcolic/fblib.py      standard FBs: step() + advance(k)
stconcolic/interp.py     scan-cycle interpreter: user FBs (flattened), functions, clock, value summaries
stconcolic/engines.py    accel (ours), unroll, statepool (STAutoTester-like), freeq (SymPLC-like)
stconcolic/monotone.py   convexity analysis guarding fast-forward
stconcolic/mutate.py     mutation operators ROR/LCR/AOR/NEG/CRP/SDL
tools/fetch_oscat.py     downloads OSCAT BASIC, extracts timing FBs + dependencies, builds harnesses
bench/*.st               7 hand-written PLC programs
run_eval.py              coverage experiments  (results/raw, git-ignored)
mutation_eval.py         mutation analysis     (results/mutation, git-ignored)
scale_eval.py            timer-scaling experiment
analysis.py, plots.py    tables (results/summary/) and figures (results/*.png)
tests/test_semantics.py  semantics, advance(k) == k steps, fast-forward == naive replay, ...
```

## Reproduce

```
pip install -r requirements.txt
python tests/test_semantics.py
python tools/fetch_oscat.py                       # external/ (OSCAT license, not committed)
python run_eval.py --set own --seconds 40         # resumable; also --set app/lib --seconds 20/10
python mutation_eval.py --set own                 # and --set app
python scale_eval.py --scales 0.1 1 10 100 1000
python analysis.py --set own app lib --detail ; python plots.py
```

## Benchmarks

| set | programs | what |
|---|---|---|
| own | 7 | hand-written machine logic: tank, star-delta, pedestrian crossing, pump alternation, conveyor, garage door, counter-only control |
| app | 41 | OSCAT BASIC timing FBs, each wrapped in a PROGRAM that fixes its TIME parameters to realistic values (5 s / 30 s / 2 min / 10 min), i.e. how the FB appears in a configured plant |
| lib | 56 | the same OSCAT FBs with TIME parameters left as free inputs (the unit-test view) |

Of 75 OSCAT POUs that use timers or the clock, 57 are supported. The rest use structs,
strings, pointers, 2-D arrays or functions missing from the RuSTy port.

**Not used: Agents4PLC.** Only 21 of its tasks ship reference code, and only one of those
uses a timer.

## Results

Budget per engine and program: own 40 s, app 20 s, lib 10 s, on a 2-core VM with two engines
in parallel and a single run each. Coverage is real branch coverage from replay. The full
tables are in `results/summary/tables.txt` and figures in `results/*.png`.

| set | metric | **accel** | unroll | statepool | freeq real |
|---|---|---|---|---|---|
| own (7) | branch coverage | **95.5%** | 62.8% | 91.0% | 62.8% |
| | best-known coverage reached | **7/7** | 1 | 3 | 1 |
| | mutation score (277 mutants) | **65.0%** | 31.0% | 50.9% | 30.3% |
| app (41) | branch coverage | **88.2%** | 73.5% | 74.0% | 73.6% |
| | best-known coverage reached | **38/41** | 16 | 25 | 17 |
| | first to reach best coverage | **29** | 4 | 7 | 1 |
| | mutation score (1170 mutants) | **50.9%** | 34.6% | 39.7% | 33.8% |
| lib (56) | branch coverage | **90.8%** | 90.1% | 88.3% | 83.6% |

- **app, head to head against statepool:** accel wins on 16 programs, ties on 22, loses on 3
  (FT_TN8, RMP_SOFT, _RMP_NEXT). When both reach the same coverage, accel gets there a median
  2.8× faster; on the own set the median is 25×.
- **Configuration is what makes these programs hard.** With free TIME parameters (lib), the
  solver simply picks tiny timeouts, so every approach does about equally well. accel
  does not lose anything there. Once the parameters are fixed to realistic values (app), the
  baselines fall about 15 percentage points behind.
- **Timer scaling** (tank_fill, every timer × factor up to ×1000, i.e. 16.7 h): accel reaches
  full coverage in 0.8–1.4 s at every factor. statepool, in its better variant, needs 2–14 s
  at ×0.1–×1 and times out from ×10 on (`results/scaling_tank_fill.png`).
- **SymPLC-style timer abstraction claims coverage that isn't real.** On own/garage_door it
  claims 35 outcomes; the real coverage is 28, and 35 is more than is reachable at all. On
  the six own timer benchmarks, 49–80% of its tests take a different path when replayed. On
  26 of 41 app programs it claims more coverage than it really achieves.

Mutation kills are counted only at cycles that both the original and the mutant actually
execute. This can under-count kills but never invents them. On tank_fill, the fast-forward
kill set equals the naive-replay kill set.

## Threats and limitations

- **Baselines are re-implementations**, because SymPLC and STAutoTester are not public. The
  statepool "hold" variant tries the previous cycle's inputs first, which makes it stronger
  than the paper's version.
- **The own benchmarks were written by me.** The OSCAT sets are external, but the TIME values
  in the app harnesses are my choice.
- **Single runs, wall-clock budgets on a shared 2-core VM, no confidence intervals.**
- **Semantics:** integers are unbounded (no overflow or DWORD wrap); REAL is z3 Real; bit
  operations, shifts and trig are concretized; FOR bounds are concretized. No structs,
  strings or pointers.
- **Witness suites are coverage-minimal.** Mutation scores reflect *those* suites. Example:
  on GEN_RMP accel's 2-test suite kills fewer mutants than the longer suites of the other
  engines, even though coverage is equal.
- **Remaining misses:** own/garage_door "two obstructions, then auto-close" (needs two
  separate mid-phase events), and some OSCAT branches that are infeasible or need very
  specific REAL values.

## Next steps

1. Repeated runs (≥5 seeds) with fixed CPU allocation, then statistics (Vargha–Delaney Â12).
2. More real code: TwinCAT `.TcPOU` import (e.g. via `blark`), structs/strings, and
   industrial programs if they can be shared.
3. DWORD/TIME wrap-around semantics (bit-vectors) to find overflow bugs.
4. Optional headline experiment: differential concolic testing of LLM-generated ST against
   reference solutions.
