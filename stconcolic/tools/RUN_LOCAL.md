# Running the full evaluation on your own machine

The cloud sandbox has 2 cores and a 3-minute limit per command, which makes a full run take
about 6 hours of babysitting. On a normal 8-core laptop it takes about 1–1.5 hours unattended.

All budgets are **CPU time per run**, so parallel jobs do not change the results, as long
as `--jobs` stays at or below the number of *physical* cores. Every step can be resumed:
press Ctrl+C at any time and run the same command again later.

## Recommended: everything inside WSL (Ubuntu)

AFL only runs on Linux. Running everything in WSL keeps the order right, because mutation
analysis uses the test suites of *all* engines, AFL included.

```bash
# one-time setup (in an Ubuntu WSL shell)
sudo apt update && sudo apt install -y python3-pip python3-venv gcc make
cd /mnt/c/Git/Uni/CS264/stconcolic
python3 -m venv ~/stc-venv && source ~/stc-venv/bin/activate
pip install -r requirements.txt
(cd external/afl && make clean >/dev/null; make -j)      # rebuild AFL for your machine

# full run (resumable)
python tools/run_all.py --afl --jobs 6
```

Tip: WSL is much faster on its own file system than on `/mnt/c`. If the run feels slow,
copy the folder over (`cp -r /mnt/c/Git/Uni/CS264/stconcolic ~/`), run it there, then copy
`results/` back.

## Windows only (no AFL)

```powershell
cd C:\Git\Uni\CS264\stconcolic
py -m pip install -r requirements.txt
py tools\run_all.py --jobs 6
```
If you add AFL results later in WSL, rerun mutation with `--force` so that it picks up the
AFL suites: `python mutation_eval.py --set own --force` (likewise for `app` and `tc`).

## What gets produced

| step | output |
|---|---|
| concolic engines (5 seeds) | `results/raw/*.json` |
| AFL baselines | `results/raw/*afl_*.json` |
| mutation analysis | `results/mutation/` |
| overflow / div0 / out-of-bounds hunt | `results/bughunt/` |
| tables, statistics, plots | `results/summary/tables.txt`, `results/*.png` |

The current raw results (own, tc, uptime done; app 404/1025) are already in `results/raw`,
so those are skipped. Older results from before the semantic fixes are kept in
`results/raw_v1`, `results/mutation_v1` and `results/bughunt_v2` for reference.

## Optional checks (a few minutes each)

```bash
python tools/ff_check.py --set lib --tests 10     # acceleration vs. naive execution, expect 0
python tools/cgen_check.py external/oscat_app/*.st # C backend vs. interpreter, expect "ok"
python tests/test_semantics.py
```
