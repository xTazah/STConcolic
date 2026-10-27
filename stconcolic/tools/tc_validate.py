"""Run the exported validation tests on a real TwinCAT 3 runtime (Windows side, pyads).

Prerequisites (see validation/README.md):
  * the generated PLC project (validation/plc) is built and running on the target
  * pip install pyads   (uses the local TwinCAT ADS router)

usage:
  python tools/tc_validate.py --ams 199.4.42.250.1.1 [--port 851] [--only own tc] [--max-minutes 60]
Results: validation/results/<test id>.json  (resumable; existing results are skipped)
"""
import argparse
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VAL = os.path.join(HERE, "validation")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--ams", required=True, help="AmsNetId of the runtime, e.g. 199.4.42.250.1.1")
    ap.add_argument("--port", type=int, default=851, help="ADS port of the PLC (851 = first PLC)")
    ap.add_argument("--ip", default=None, help="IP of the target if it is not the local router")
    ap.add_argument("--only", nargs="*", help="restrict to sets or benchmark names")
    ap.add_argument("--max-minutes", type=float, default=0, help="stop after this wall time")
    ap.add_argument("--redo", help="file with test ids whose existing results are discarded and rerun")
    a = ap.parse_args()

    import pyads
    meta = json.load(open(os.path.join(VAL, "tests.json")))
    maxi, maxo, cap = meta["maxi"], meta["maxo"], meta["cap"]
    os.makedirs(os.path.join(VAL, "results"), exist_ok=True)
    plc = pyads.Connection(a.ams, a.port, a.ip) if a.ip else pyads.Connection(a.ams, a.port)
    plc.open()
    print("ADS state:", plc.read_state())
    if a.redo:
        for tid in open(a.redo).read().split():
            p = os.path.join(VAL, "results", f"{tid}.json")
            if os.path.exists(p):
                os.remove(p)
    logf = open(os.path.join(VAL, "run.log"), "a")

    def log(msg):
        print(msg, flush=True)
        logf.write(time.strftime("%H:%M:%S ") + msg + "\n")
        logf.flush()

    t_start = time.time()
    todo = [t for t in meta["tests"]
            if not a.only or t["set"] in a.only or t["bench"] in a.only]
    for n, t in enumerate(todo):
        out = os.path.join(VAL, "results", f"{t['id']}.json")
        if os.path.exists(out):
            continue
        if a.max_minutes and time.time() - t_start > a.max_minutes * 60:
            print("time limit reached")
            break
        log(f"start {t['id']} ({t['cycles']} cycles)")
        segs = t["segments"]
        seg_in = [0.0] * (cap * maxi)
        seg_rep = [0] * cap
        for k, (row, rep) in enumerate(segs):
            seg_in[k * maxi:k * maxi + len(row)] = row
            seg_rep[k] = rep
        # wait until idle
        while plc.read_by_name("GVL_STCV.bBusy", pyads.PLCTYPE_BOOL):
            time.sleep(0.05)
        plc.write_by_name("GVL_STCV.nUut", t["uut"], pyads.PLCTYPE_INT)
        plc.write_by_name("GVL_STCV.nSegs", len(segs), pyads.PLCTYPE_UDINT)
        plc.write_by_name("GVL_STCV.aSegRep", seg_rep, pyads.PLCTYPE_UDINT * cap)
        plc.write_by_name("GVL_STCV.aSegIn", seg_in, pyads.PLCTYPE_LREAL * (cap * maxi))
        plc.write_by_name("GVL_STCV.bDone", False, pyads.PLCTYPE_BOOL)
        plc.write_by_name("GVL_STCV.bStart", True, pyads.PLCTYPE_BOOL)
        deadline = time.time() + t["cycles"] * 0.010 * 2 + 15
        while not plc.read_by_name("GVL_STCV.bDone", pyads.PLCTYPE_BOOL):
            if time.time() > deadline:
                log(f"timeout on {t['id']}")
                break
            time.sleep(0.1)
        ncyc = plc.read_by_name("GVL_STCV.nCycles", pyads.PLCTYPE_UDINT)
        exc_cycle = plc.read_by_name("GVL_STCV.nExcCycle", pyads.PLCTYPE_UDINT)
        exc_code = plc.read_by_name("GVL_STCV.nExcCode", pyads.PLCTYPE_UDINT)
        exc = None if exc_cycle == 0xFFFFFFFF else {"cycle": exc_cycle, "code": exc_code}
        if exc:
            log(f"   runtime exception 0x{exc_code:X} in cycle {exc_cycle}")
        flat = plc.read_by_name("GVL_STCV.aLog", pyads.PLCTYPE_LREAL * (cap * maxo))
        nout = len(t["outputs"])
        rows = [list(flat[c * maxo:c * maxo + nout]) for c in range(min(ncyc, cap))]
        json.dump({"id": t["id"], "cycles": ncyc, "log": rows, "exception": exc,
                   "wall": time.time() - t_start}, open(out, "w"))
        log(f"[{n + 1}/{len(todo)}] {t['id']}: {ncyc} cycles")
    plc.close()


if __name__ == "__main__":
    sys.exit(main())
