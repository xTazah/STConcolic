(* Star-delta motor starter with restart lockout, speed supervision and fan run-on. *)
PROGRAM StarDelta
VAR_INPUT
    start_btn : BOOL;
    stop_btn  : BOOL;
    overload  : BOOL;
    speed_ok  : BOOL;
END_VAR
VAR_OUTPUT
    k_main  : BOOL;
    k_star  : BOOL;
    k_delta : BOOL;
    fan     : BOOL;
    fault   : BOOL;
END_VAR
VAR
    step        : INT := 0;
    t_star      : TON;
    t_gap       : TON;     (* dead time between star and delta contactor *)
    t_speed     : TON;
    t_lockout   : TON;
    t_fan       : TOF;
    lockout     : BOOL;
    starts      : INT;
    interlock_violation : BOOL;
END_VAR

t_star(IN := step = 1, PT := T#8s);
t_gap(IN := step = 2, PT := T#80ms);
t_speed(IN := step = 3 AND NOT speed_ok, PT := T#2s);
t_lockout(IN := lockout, PT := T#30s);
t_fan(IN := k_main, PT := T#2m);
fan := t_fan.Q;

IF t_lockout.Q THEN
    lockout := FALSE;
END_IF;

IF overload THEN
    fault := TRUE;
    step := 0;
ELSIF stop_btn AND step <> 0 THEN
    step := 0;
    lockout := TRUE;
END_IF;

CASE step OF
0:  k_main := FALSE; k_star := FALSE; k_delta := FALSE;
    IF start_btn AND NOT stop_btn AND NOT fault AND NOT lockout THEN
        step := 1;
        starts := starts + 1;
    ELSIF fault AND NOT overload AND stop_btn THEN
        fault := FALSE;   (* acknowledge *)
    END_IF;
1:  k_main := TRUE; k_star := TRUE; k_delta := FALSE;
    IF t_star.Q THEN
        step := 2;
    END_IF;
2:  k_star := FALSE;
    IF t_gap.Q THEN
        step := 3;
    END_IF;
3:  k_delta := TRUE;
    IF t_speed.Q THEN
        fault := TRUE;    (* motor did not reach speed *)
        step := 0;
    END_IF;
END_CASE;

IF k_star AND k_delta THEN
    interlock_violation := TRUE;   (* must be unreachable *)
END_IF;
IF fan AND NOT k_main AND t_fan.ET > T#90s THEN
    starts := 0;     (* deep: fan has been running on for > 90 s after stop *)
END_IF;
END_PROGRAM
