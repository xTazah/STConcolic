(* Lead/lag pump station with duty rotation, lag assist delay and dry-run protection. *)
PROGRAM PumpAlt
VAR_INPUT
    lvl_low  : BOOL;   (* level above low switch *)
    lvl_high : BOOL;   (* level above high switch *)
    flow_ok  : BOOL;
    ack      : BOOL;
END_VAR
VAR_OUTPUT
    p1, p2   : BOOL;
    alarm    : BOOL;
END_VAR
VAR
    lead_is_p1 : BOOL := TRUE;
    lead_run   : BOOL;
    lag_run    : BOOL;
    t_rotate   : TON;
    t_lag      : TON;
    t_dry      : TON;
    t_min_off  : TON;
    fault_rs   : RS;
    rotations  : INT;
END_VAR

(* lead pump: start on high, run until low switch clears *)
IF lvl_high AND NOT fault_rs.Q1 THEN
    lead_run := TRUE;
ELSIF NOT lvl_low THEN
    lead_run := FALSE;
END_IF;

(* lag pump assists if level stays high for 15 s *)
t_lag(IN := lead_run AND lvl_high, PT := T#15s);
IF t_lag.Q THEN
    lag_run := TRUE;
ELSIF NOT lvl_high THEN
    lag_run := FALSE;
END_IF;

(* dry-run protection: running but no flow for 5 s *)
t_dry(IN := lead_run AND NOT flow_ok, PT := T#5s);
fault_rs(SET := t_dry.Q, RESET1 := ack AND flow_ok);
IF fault_rs.Q1 THEN
    lead_run := FALSE;
    lag_run := FALSE;
    alarm := TRUE;
ELSE
    alarm := FALSE;
END_IF;

(* duty rotation after 10 minutes of lead runtime, only when pump is stopped *)
t_rotate(IN := lead_run OR (t_rotate.Q AND NOT lead_run), PT := T#10m);
t_min_off(IN := NOT lead_run, PT := T#3s);
IF t_rotate.Q AND NOT lead_run AND t_min_off.Q THEN
    lead_is_p1 := NOT lead_is_p1;
    rotations := rotations + 1;
END_IF;

IF lead_is_p1 THEN
    p1 := lead_run; p2 := lag_run;
ELSE
    p2 := lead_run; p1 := lag_run;
END_IF;
END_PROGRAM
