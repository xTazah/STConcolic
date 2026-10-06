# stconcolic: timer-aware concolic testing for IEC 61131-3 Structured Text

This is a CS264 final-project prototype (spike, Oct 2026). It is a concolic test generator
for PLC programs. It treats **time** as something the solver can reason about. Prior
multi-cycle tools for ST (SymPLC, STAutoTester, PLCAutoTester) instead unroll cycles one by
one or track concrete states.

## The core idea

A typical PLC program sits in a state until a timer fires (`IF t_fill.Q THEN ...`). With a
10 ms scan cycle, a 60 s timer takes 6,000 cycles to fire. The cycles in between are
**stutter cycles**: they have the same inputs, the same path and the same discrete state,
and only the timers' elapsed time (`ET`) grows.

1. **Precise timer semantics.** TON/TOF/TP, R_TRIG/F_TRIG, CTU, SR/RS are implemented
   cycle-accurately and without branches (ITE/MIN terms), so they add no paths
   (`stconcolic/fblib.py`).
2. **Stutter-run compression (symbolic).** A test is a list of input *segments*. Consecutive
   stutter cycles within a segment are grouped into a run. Each run's length `L` becomes a
   solver variable, and the timers' state at the end of the run is
   `ET = min(ET0 + (L-2)*dt, PT)` (`advance()` in fblib). Flipping a branch like `t.Q` makes
   the solver choose how long to wait.
3. **Concrete fast-forward.** When the generated tests are executed, stutter runs are skipped
   by a galloping/binary search on how many cycles to skip. This needs O(log L) executed
   cycles instead of L. It relies on the predicates on `ET` being monotone, so the set of
   cycles that stay on the same path is an interval.
   Every witness test is **replayed cycle-by-cycle without fast-forward** as ground truth.
4. **Value summaries.** As in MultiSE (lecture 3), an IF/CASE whose arms only assign variables
   is merged into ITE terms instead of being forked. Its branch conditions are kept as "soft"
   constraints: they can still be negated, but they are not added to the path condition of
   later branches. All engines use this.

## Layout

```
stconcolic/st.lark      ST grammar subset (Lark, LALR)
stconcolic/parser.py    AST with branch ids and syntactic branch regions
stconcolic/cval.py      concolic values (concrete, z3-or-None)
stconcolic/fblib.py     standard FBs: step() + advance(k) for stutter runs
stconcolic/interp.py    one scan cycle, concolic; value-summary merging
stconcolic/engines.py   accel (ours), unroll, statepool (STAutoTester-like), freeq (SymPLC-like)
bench/*.st              7 hand-written PLC programs (6 timer-heavy, 1 counter-only control)
run_eval.py             one JSON per (bench, engine) in results/raw; --summary prints table
scale_eval.py           timer-scaling experiment (multiplies every T# literal)
plots.py                results/coverage_over_time.png, results/scaling_tank_fill.png
tests/test_semantics.py timer semantics + advance(k) == k steps (randomized) + symbolic k
```

Run: `pip install z3-solver lark`, then `python tests/test_semantics.py`,
`python run_eval.py --seconds 40`, `python run_eval.py --summary`, `python plots.py`.

## Baselines

All engines share the same interpreter, and coverage is always the coverage of the
replayed tests under exact semantics.

- **unroll**: classic multi-cycle concolic testing. Each cycle has its own symbolic input
  vector, and tests grow by one cycle at a time.
- **statepool**: a re-implementation of the STAutoTester/PLCAutoTester algorithm. It runs BFS
  over concrete PLC states (all non-input variables, including timer internals) and
  single-cycle DSE per state. The "hold" variant also tries the previous cycle's inputs
  first, which makes it stronger than the paper's version.
- **freeq**: SymPLC-style timer abstraction. Each timer's Q (and ET) is a fresh unconstrained
  value every cycle. The engine reports both *claimed* coverage (under the abstraction) and
  *real* coverage (on replay).

## Spike results (40 s budget per engine, 2-core VM, single run)

Branch outcomes covered, with the time of the last coverage gain. For freeq, the bracket
shows the claimed coverage.

| benchmark | accel (ours) | unroll | statepool | freeq real [claimed] | max reachable* |
|---|---|---|---|---|---|
| tank_fill (60/30/20 s timers) | **27 @0.7s** | 13 | 27 @35s | 13 [27] | 27 |
| star_delta (8 s, 2 min TOF) | **26 @1.3s** | 15 | 26 @36s | 15 [26] | 26 |
| ped_crossing (30/15/10 s) | 28 @0.9s | 16 | **29 @17s** | 16 [29] | 29 |
| pump_alt (10 min rotation) | **14 @1.4s** | 10 | 11 | 10 [14] | 14 |
| conveyor (2 min idle, counter) | **14 @1.8s** | 11 | 12 | 12 [14] | 14 |
| garage_door (5 min, 3 min) | **34 @10s** | 28 | 33 | 28 [**35**] | 35 |
| batch_counter (no long timers) | 5 | 5 | 4 | 5 [6] | ≤6 |

\* Determined by hand. Each benchmark has at least one infeasible branch outcome, e.g. a
`CASE` with no ELSE whose fall-through can't happen, or the star-delta interlock violation.

**Timer scaling (tank_fill, every timer × factor, up to 16.7 h timers):** accel reaches
full coverage in 0.6–1.1 s at every scale from ×0.1 to ×1000. statepool needs 1–3 s at ×0.1
and 12–31 s at ×1, and is stuck at 13/28 within 75 s at ×10 and ×100. See
`results/scaling_tank_fill.png`.

**Ground truth:** every accel witness up to 3 M cycles was replayed cycle-by-cycle without
fast-forward. There were 0 validation failures. Witnesses above that limit (only in the ×100
and ×1000 scaling runs) were skipped.

**freeq claims infeasible coverage:** e.g. 35 claimed vs 28 real on garage_door, and 35 is
more than the true maximum. On the six timer benchmarks, the abstract path differs from
the replayed path in 43–79% of generated tests.
This makes concrete the problem with SymPLC's boolean timer abstraction.

## Known gaps

- **Two outcomes accel misses:** `ped_crossing` "button pressed again while flashing" and
  `garage_door` "two obstructions, then auto-close". Both need an input change *in the middle*
  of a phase, while the branch that motivates it is already covered elsewhere. Inputs can
  only change at segment boundaries, and the search does not place them there. statepool
  finds the ped_crossing one, given enough time. Candidate fixes: target-directed search,
  or segment splitting at run boundaries.
- **The benchmarks are mine, so they are biased.** OSCAT, Agents4PLC and STMutants are needed
  next.
- Integers are unbounded z3 Ints, so there is no overflow. REAL is treated as integer. FOR
  loop bounds are concretized. No arrays, structs, user FBs or methods yet.
- Fast-forward assumes timer predicates are monotone in ET. Something like
  `ET MOD 1000 < 500` breaks this; it should be detected statically and fast-forward
  disabled. Validation replay currently guards against it.
- Results are from a single run per configuration with no repetitions. Wall-clock times are
  noisy (two engines run in parallel on 2 cores).

## Next steps

1. Front end for real code: use `blark` for TwinCAT `.TcPOU` files, then OSCAT function
   blocks that use timers.
2. External benchmarks: Agents4PLC (96 tasks with specs) and the STMutants mutation score.
3. Search: directed segment splitting for the two misses above, and acceleration for affine
   counters (`cnt := cnt + 1` per cycle).
4. Optional headline experiment: differential concolic testing of LLM-generated ST against
   reference solutions.
