# Paper: ICLR 2026 format (2026-11-30)

The current paper is `Paper_ICLR/main.tex` (9 pages main text, anonymous submission mode,
no appendix; build with `latexmk -pdf main.tex`). `Paper/` is the older long thesis-style
draft and is no longer kept in sync. Two red `\authortodo` items remain: the machine
description in the protocol paragraph, and the LLM-usage statement (review it).

Changes made while closing the draft notes: the exactness proof exposed a real soundness
gap (an accumulator fed by a non-affine value was extrapolated wrongly); `rates.py` now
requires every integer store on a run to be affine at its observed rate
(`STRICT_STORES`, regression test `test_ff_store_rates`). GEN_SQR, RMP_W and SIGNAL were
re-run (coverage unchanged; app mutation score 51.0 -> 50.9). Timer scaling was re-run in
`results/scaling_v2`; figure from `tools/paper_figs.py`.

# Next research steps (as of 2026-11-30)

Ordered by value for the paper. Every step says which part of the paper it updates; search
for the matching `\draftnote` in `Paper/chapters/*.tex`. Run all commands in
`stconcolic/` (WSL, inside the venv from `tools/RUN_LOCAL.md`), unless a step says Windows.

## Review round (2026-11-30)

Done in the paper: ablation explained, benchmark counts, Table 2 as capability comparison
with afl_long/afl_huge columns and the odds argument, "hunting mode" framing, baselines
"not publicly available", soundness bugs moved out of the contributions, related work
(GATeL, Lurette, ICSFuzz; Mikaitis arXiv checked), equivalent-mutant sample
(`results/mutation/equiv_own*.json`, `tools/mutant_equiv*.py`).

Open, red `\pending` in the paper: run `python tools/run_review.py --jobs 6` in WSL
(300 s budget on own+tc in `results/raw_long`, AFL with 1e8/1e9 caps on uptime), then
I fill RQ1 and Table 2 from `results/summary/review.txt`. OSCAT report: see
`OSCAT_CLK_PULSE_report.md` (check on TwinCAT first).

## 0. REAL accumulator stalls — a second class of long-uptime bugs (updated 2026-11-17)

**Idea.** A REAL totalizer `x := x + c` stops counting once `c` is below half an ulp of
`x` (absorption). Starting from 0 this happens after 2^24–2^25 additions: **47–93 h at a
10 ms cycle, under 10 h at 1 ms**, whatever the increment is. It is a known field problem
(totalizers, run-time meters, integrators; OSCAT ships `FT_INT2` and a `REAL2` type because
of it), and no test generator reaches it by unrolling.

**Technique.** Inside one binade a float is an integer multiple of its ulp, so
`x := x + c` is *exactly* affine on the mantissa. The engine treats a moving REAL like an
integer counter: the signature holds (binade, exact delta), the run is fast-forwarded, and
the wrap cap gets a *binade cap*. `rates.py` only allows it when every assignment to the
variable is `x := x ± constant` (once per cycle, not in a loop) or a copy. The solver
cannot aim at a stall (absorption is invisible in real arithmetic), so it aims at the
precondition "the increment is nonzero" (`('ACT', line)` targets) and the engine then
holds those inputs for 2^27 cycles.

**Results (your local run and TwinCAT check, 2026-11-17).**

| claim | result |
|---|---|
| acceleration is exact | `ff_check --float-accel`: 0 mismatches on all seven sets (3 slow `FT_AVG` tests skipped) |
| stalls found by the solver | `run_seconds` 63.7 h, `flow_totalizer` 46.6 h, `energy_meter` 62.2 h, OSCAT `INTEGRATE` and `FT_INT` 46.6 h; each found in ≤ 0.1 s |
| witnesses are real | C replay 6/6; plain interpreter: `FT_INT` last changes in cycle 16,780,527; TwinCAT: all four accumulators stall at the predicted addition and value |
| OSCAT's fix does not stall | `FT_INT2` still changes in cycle 39,999,999 of 4·10^7 |
| baselines (5 seeds, 30 s) | accel_fp 5/5 on all three; accel, unroll, statepool, freeq, afl_seg, afl_cyc 0/5; **afl_long 5/5 on `run_seconds` (28 s)**, 0/5 on the other two |
| coverage | accel_fp 6/6 and 4/4 on `energy_meter` / `flow_totalizer` (accel 5/6, 3/4); afl_seg also reaches 4/4 on `flow_totalizer` |
| noise | 3 of 9 stall reports (`FLOW_METER`, `FT_PIWL`, `FT_PDT1`) are input-induced, not uptime bugs |

Files: `results/bughunt_fp/report.txt`, `c_confirm.txt`, `results/ffcheck_fp/full_*.txt`,
`results/summary/tables.txt` (fp table at the end), `results/naive_long/`,
`validation/stall_check/result.json`, `results/fp_run.log`. Rerun everything with
`python tools/run_fp.py --afl --long --jobs 6` (WSL, about 100 min).

**Honest reading.** The technique and its validation are solid. The real-code evidence is
thin: one known OSCAT weakness and three programs of ours. A real project with a REAL
totalizer or run-time meter (old step 5) would strengthen it most. Open work: label
input-induced stall reports automatically (e.g. only report stalls after a run of ≥ 10^6
cycles).

**Paper (merged 2026-11-17, builds, 31 pages).** New Section "Floating-point accumulators"
and a "Stall events" paragraph in the approach; RQ4 has two new tables (stalls found,
engine comparison) and "Are the witnesses real?"; related work has a paragraph on
floating-point accumulation; abstract, introduction, implementation, threats and
conclusion are updated. Still to do by hand: verify the five new bib entries (marked
"VERIFY" in `references.bib`), and decide whether the Patriot example
(`gao1992patriot`, in the bib, not cited) belongs in the introduction.

**Remaining limits.**
- `FT_INT2` and `METER` run, but cannot be accelerated (compensated summation is not a
  plain accumulator) and the C backend does not translate struct-valued functions.
- The solver picks the rate only through the activation target; `L · rate` stays
  nonlinear (`float_sym_rate` exists, off, untested).
- One change reaches the existing engines: a REAL input may keep a declared default
  outside ±1e9. No program in own, app, tc or uptime has such a default (checked), so the
  published tables cannot change; in lib it affects `FT_INT` and `FT_PIWL`.
- `keep_unrelated` (inputs a query does not mention keep their value) is on only for
  `accel_fp` and `bug_hunt --fp`.

### Other things I found while looking (not implemented)

1. **Mutation score is held down by zero-valued data inputs — the cheapest big win.**
   With seed 0 the accel suite for `FILTER_I` is one 2-cycle test with X = 0 and kills
   0/26 mutants; `afl_cyc` kills 24/26. Same for `FILTER_DW` (0 vs 15), `GEN_RMP` (2 vs
   27), `SCHEDULER` (4 vs 29), `FT_PT1` (8 vs 21). Give inputs that the path condition
   leaves free a seeded random nonzero value when a witness is stored, then rerun
   `mutation_eval.py`. Not novel, but RQ2 currently undersells the tool.
2. **Clock-functional REAL ramps** (`FT_PROFILE`, `TUNE`, `GEN_RMP`): the REAL output is
   recomputed from the clock every cycle, so those cycles never stutter. If no changing
   REAL is read before it is written, jumping the clock and executing one cycle is exact.
   Clean idea, but I expect only a few branches of gain.
3. **Hybrid search** (old step 3) is now mostly there: `seed_holds` in `SegmentConcolic`
   submits long holds of random input vectors.

## 1. Final TwinCAT validation (about 1.5 h, mostly waiting) — RQ5, the most important

The input-reapplication fix changes the expected outputs, and the 133 old results predate
it. Keep the same 309 tests and regenerate the expected outputs and the PLC code:

```bash
mv validation/results validation/results_v1          # keep the old ones
python tools/tcexport.py --reuse-tests validation/tests_v1.json
```

Then on Windows:

1. In XAE, delete the old generated POUs/GVLs and re-add everything from
   `validation/plc/`: drivers, `GVL_STCV`, `MAIN`, `T_PLC_MS`, `T_PLC_US`, and the UUT FBs.
   Build, activate, start.
2. Run the tests, then compare:
   ```powershell
   py tools\tc_validate.py --ams 199.4.42.250.1.1        # resumable; about 1 h for 309 tests
   py tools\tc_compare.py --detail > validation\compare.txt
   ```

Send me `validation/compare.txt` (or the `validation/results` folder). I'll explain the
remaining divergences and update RQ5 and the abstract.

## 2. Re-run timer scaling (about 20 min) — RQ3, Fig. scaling

```bash
python scale_eval.py --bench tank_fill   --scales 0.1 1 10 100 1000 --seconds 60 --jobs 6
python scale_eval.py --bench garage_door --scales 0.1 1 10 100 1000 --seconds 60 --jobs 6
python plots.py
```

## 3. Hybrid search (implementation, about 1 day) — closes the RQ1 losses

The losses against AFL are on `FT_TN16`, `FT_TN64` and `GEN_RMP`. Idea: before or during
the concolic search, also submit random long holds (random inputs, repeat counts drawn
log-uniformly from 10 to 10^7), for example as an extra exploration move in
`SegmentConcolic.run`. Add it as a new engine `hybrid`, so that `accel` stays unchanged.
Ask me to implement it. Afterwards:

```bash
python run_eval.py --set app --seconds 8 --seeds 0 1 2 3 4 --engines hybrid --jobs 6
python run_eval.py --set own --seconds 30 --seeds 0 1 2 3 4 --engines hybrid --jobs 6
python analysis.py --out results/summary
```

## 4. Statistics for the paper text (5 min)

```bash
python analysis.py --set own app tc --detail --out results/summary   # per-program tables
python tools/bug_hunt.py --report > results/bughunt/report.txt
```

Also re-check the statepool default vs. random-input numbers in RQ1 (seed 0 vs. seeds 1–4
in `results/raw/own__*__statepool__s*.json`).

## 5. More real code (open-ended) — external validity

- Industrial projects from Beckhoff colleagues: import with
  `python tools/tcimport.py <PLC project folder>`. This writes one `.st` file to
  `external/twincat/`; add `(* UUT <POU name> *)` at the end to choose the unit under test
  (one file per UUT, like `conveyor_cell__MAIN.st`). Then run
  `python tools/bug_hunt.py --set tc` and `run_eval.py --set tc`. Even 2–3 real projects
  would strengthen the paper a lot.
- Tc2_Utilities / Tc3 libraries (if license permits): look for blocks similar to
  CLK_PULSE (pulse counters, operating-hour counters).

## 6. Report the CLK_PULSE finding (15 min)

Write a short issue for the OSCAT maintainers (forum or the GitHub mirror). Include the
witness from `results/bughunt/app__CLK_PULSE.json`: `PT`, `N = 0`, 32,767 pulses, and
`CNT` becomes negative. Mention in RQ4 that it was reported.

## 7. Optional: bounded model checking baseline

CBMC on the C backend (`stconcolic/cgen.py`, non-segmented harness with `__CPROVER_assume`
on inputs), unrolled to k = 1,000 / 10,000 cycles. It would show that BMC cannot reach
day-scale bugs either. Only worth doing if a reviewer would ask for it.

## Paper workflow

- Build: `cd Paper && latexmk -pdf main.tex`. The title page shows how many draft notes
  are still open.
- `\draftnote{text}` prints text in red italics (still needs work); `\draftcomment{note}`
  is a remark for yourself; `\begin{draftblock} ... \end{draftblock}` marks whole
  paragraphs.
- Final version: change `\usepackage{draftnotes}` to `\usepackage[final]{draftnotes}`.
  The notes then become normal text and the comments disappear.
