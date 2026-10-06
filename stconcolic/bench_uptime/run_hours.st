(* Motor run-time meter in signed milliseconds (DINT). Service is due after 500 h, but the
   accumulator overflows after 2^31 ms = 24.8 days of motor run time, turns negative and
   silently clears the service request. *)
PROGRAM RunHours
VAR_INPUT
    motor_on : BOOL;
    ack      : BOOL;
END_VAR
VAR_OUTPUT
    service_due : BOOL;
    meter_fault : BOOL;
END_VAR
VAR
    run_ms : DINT;
    now    : DWORD;
    last   : DWORD;
    init   : BOOL;
END_VAR

now := T_PLC_MS();
IF NOT init THEN
    last := now;
    init := TRUE;
END_IF;
IF motor_on THEN
    run_ms := run_ms + DWORD_TO_DINT(now - last);
END_IF;
last := now;

IF run_ms > 1800000000 THEN          (* 500 h *)
    service_due := TRUE;
ELSIF ack THEN
    service_due := FALSE;
END_IF;
IF run_ms < 0 THEN
    meter_fault := TRUE;             (* BUG: reachable only through the DINT overflow *)
    service_due := FALSE;
END_IF;
END_PROGRAM
