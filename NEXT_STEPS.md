# Next research steps (as of 2026-10-28)

Ordered by value for the paper. Every step says which part of the paper it updates; search
for the matching `\draftnote` in `Paper/chapters/*.tex`. Run all commands in
`stconcolic/` (WSL, inside the venv from `tools/RUN_LOCAL.md`), unless a step says Windows.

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
