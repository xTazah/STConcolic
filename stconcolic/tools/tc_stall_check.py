"""Read the result of PRG_StallCheck from a TwinCAT runtime (pyads, Windows) and compare it
with validation/stall_check/expected.json. See validation/stall_check/README.md.

usage: py tools\\tc_stall_check.py --ams 199.4.42.250.1.1 [--port 851] [--prg PRG_StallCheck]
"""
import argparse
import json
import os
import struct
import sys
import time

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DIR = os.path.join(HERE, "validation", "stall_check")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--ams", required=True)
    ap.add_argument("--port", type=int, default=851)
    ap.add_argument("--ip", default=None)
    ap.add_argument("--prg", default="PRG_StallCheck")
    a = ap.parse_args()
    import pyads
    exp = json.load(open(os.path.join(DIR, "expected.json")))
    plc = pyads.Connection(a.ams, a.port, a.ip) if a.ip else pyads.Connection(a.ams, a.port)
    plc.open()
    t0 = time.time()
    while not plc.read_by_name(f"{a.prg}.bDone", pyads.PLCTYPE_BOOL):
        if time.time() - t0 > 120:
            sys.exit("PRG_StallCheck.bDone is still FALSE after 120 s: is the program called?")
        time.sleep(0.5)
    res, ok_all = {}, True
    for n, e in exp.items():
        stall = plc.read_by_name(f"{a.prg}.nStall{n}", pyads.PLCTYPE_UDINT)
        val = plc.read_by_name(f"{a.prg}.r{n}", pyads.PLCTYPE_REAL)
        val = struct.unpack("<f", struct.pack("<f", val))[0]
        match = [k for k in ("tool", "real_lit")
                 if e[k]["stall_add"] == stall and e[k]["value"] == val]
        res[n] = {"plc_stall_add": stall, "plc_value": val, "matches": match}
        ok_all &= "tool" in match
        print(f"{n} ({e['mirrors']}): PLC stalls at addition {stall:,} with value {val!r}")
        print(f"     tool expects {e['tool']['stall_add']:,} / {e['tool']['value']!r}; "
              f"literal-as-REAL variant {e['real_lit']['stall_add']:,} / "
              f"{e['real_lit']['value']!r}  ->  {'MATCH ' + '+'.join(match) if match else 'NO MATCH'}")
    res["lreal_control_still_moving"] = bool(plc.read_by_name(f"{a.prg}.bCtlMoving", pyads.PLCTYPE_BOOL))
    res["plc_cycles"] = plc.read_by_name(f"{a.prg}.nCycles", pyads.PLCTYPE_UDINT)
    print("LREAL control still counting:", res["lreal_control_still_moving"])
    print("RESULT:", "all four stalls match the tool" if ok_all else
          "differences - send me validation/stall_check/result.json")
    json.dump(res, open(os.path.join(DIR, "result.json"), "w"), indent=1)
    plc.close()


if __name__ == "__main__":
    main()
