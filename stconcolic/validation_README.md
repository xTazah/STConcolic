# Differential validation on a real TwinCAT 3 runtime

Goal: check that the interpreter's semantics (timers, clock, integer wrap, scan-cycle
order) match a real TwinCAT runtime. The idea is to replay the generated tests on the PLC
and compare all observable outputs cycle by cycle.

`python tools/tcexport.py` generates `validation/`:

```
validation/plc/DUTs/*.TcDUT     enums/structs used by the imported TwinCAT code
validation/plc/GVLs/*.TcGVL     GVLs of the units + snapshot GVLs + GVL_STCV (test buffers)
validation/plc/POUs/*.TcPOU     units under test (as FBs), OSCAT dependencies, drivers, MAIN
validation/tests.json           309 tests on 55 units (~22 min of PLC time at 10 ms)
validation/expected/*.json      interpreter outputs for every cycle of every test
```

## 1. Build the PLC project (TwinCAT XAE)

1. *File → New → Project → TwinCAT XAE Project*, e.g. `STCV`.
2. *PLC → Add New Item → Standard PLC Project*, e.g. `STCV_PLC`. Keep the default
   `PlcTask` at **10 ms**; it calls `MAIN`.
3. Delete the template `POUs/MAIN`. The generated `MAIN.TcPOU` replaces it.
4. Right-click each folder and choose *Add → Existing Item…*, selecting **all** files of:
   - `validation/plc/DUTs` → into `DUTs`
   - `validation/plc/GVLs` → into `GVLs`
   - `validation/plc/POUs` → into `POUs`
5. *Build → Build Solution*. If anything fails to compile, export the error list (or
   paste it) into `validation/build_errors.txt`, and I will fix the generator.
6. Choose the user-mode runtime as target (AmsNetId `199.4.42.250.1.1`). Then
   *Activate Configuration*, a 7-day trial license if prompted, *Restart in Run mode*, and
   *PLC → Login → Start*.

The project only needs the default libraries (Tc2_Standard, Tc2_System). It uses about
1.5 MB of PLC memory.

## 2. Run the tests (Windows, Python)

```
pip install pyads
cd <repo>/stconcolic
python tools/tc_validate.py --ams 199.4.42.250.1.1 --only own        # quick smoke test (~3 min)
python tools/tc_validate.py --ams 199.4.42.250.1.1                   # everything (~25 min)
```

The run can be resumed: tests that already have a result are skipped. Results go to
`validation/results/<id>.json`, i.e. into the shared folder, where I can read them directly.

## 3. Compare

```
python tools/tc_compare.py --detail
```

Each test is classified as one of:

- `exact`: every output equal in every cycle;
- `shift±k`: identical up to a k-cycle timing shift (e.g. timer rounding);
- `diverge`: a real semantic difference, reported with the first cycle and outputs.

## What the driver does

The interpreter is held to exactly the same protocol:

- **Reset before every test.** The unit is restored by `MEMCPY` from a never-called
  pristine instance, and all GVLs are restored from a snapshot taken at the first PLC cycle.
- **One segment row per PLC cycle.** Segment *k* applies its inputs for `aSegRep[k]`
  consecutive cycles. Each cycle, the driver sets the inputs (FB inputs, or the GVL
  variables the program only reads), calls the unit once, then logs every observable output
  (VAR_OUTPUTs and GVL variables written by the program).
- **Clock.** `T_PLC_MS`/`T_PLC_US` come from the task's distributed-clock time
  (`_TaskInfo[...].DcTaskTime`). The standard timers are TwinCAT's own `TON`/`TOF`/`TP`.
