(* Motor run-time meter in REAL seconds, a common idiom. Lubrication is due after 100 h
   (360,000 s). Adding 0.01 s per cycle stalls at 262,144 s (72.8 h): lubrication is never
   requested. *)
PROGRAM RunSeconds
VAR_INPUT
    motor_on : BOOL;
    ack      : BOOL;
END_VAR
VAR_OUTPUT
    lube_due : BOOL;
    warn     : BOOL;
END_VAR
VAR
    run_s : REAL;
END_VAR

IF motor_on THEN
    run_s := run_s + 0.01;
END_IF;
warn := run_s > 180000.0;            (* 50 h *)
IF run_s >= 360000.0 THEN
    lube_due := TRUE;
ELSIF ack THEN
    lube_due := FALSE;
END_IF;
END_PROGRAM
