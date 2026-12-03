(* Flow totalizer in REAL (litres). The total is integrated every cycle; a batch valve
   closes when the batch quantity is reached and a service request is raised after
   500,000 litres. In single precision the per-cycle increment (flow * 0.01 s) falls below
   half an ulp of the total long before that: the total stalls and service is never due. *)
PROGRAM FlowTotalizer
VAR_INPUT
    flow_lps  : REAL;      (* litres per second, 0 .. 50 *)
    reset     : BOOL;
END_VAR
VAR_OUTPUT
    total       : REAL;
    service_due : BOOL;
    high_usage  : BOOL;
END_VAR
VAR
    f : REAL;
END_VAR

f := LIMIT(0.0, flow_lps, 50.0);
IF reset THEN
    total := 0.0;
ELSE
    total := total + f * 0.01;
END_IF;

high_usage := total > 20000.0;
IF total >= 500000.0 THEN
    service_due := TRUE;         (* unreachable for small flows: the total stalls first *)
END_IF;
END_PROGRAM
