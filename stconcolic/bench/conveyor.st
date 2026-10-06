(* Conveyor with jam detection, idle auto-stop, part counting and ejector pulse. *)
PROGRAM Conveyor
VAR_INPUT
    run_cmd  : BOOL;
    reset    : BOOL;
    eye      : BOOL;     (* photo eye: TRUE = beam blocked *)
    reject   : BOOL;     (* vision system: part is bad *)
END_VAR
VAR_OUTPUT
    motor    : BOOL;
    ejector  : BOOL;
    jam      : BOOL;
    batch_done : BOOL;
END_VAR
VAR
    t_jam    : TON;
    t_idle   : TON;
    t_eject  : TP;
    eye_rise : R_TRIG;
    c_parts  : CTU;
    rejects  : INT;
END_VAR

IF reset THEN
    jam := FALSE;
END_IF;
motor := run_cmd AND NOT jam AND NOT batch_done;

t_jam(IN := motor AND eye, PT := T#3s);
IF t_jam.Q THEN
    jam := TRUE;
END_IF;

t_idle(IN := motor AND NOT eye, PT := T#2m);
IF t_idle.Q THEN
    motor := FALSE;      (* nothing on the belt for 2 minutes *)
END_IF;

eye_rise(CLK := eye AND motor);
t_eject(IN := eye_rise.Q AND reject, PT := T#400ms);
ejector := t_eject.Q;
IF eye_rise.Q AND reject THEN
    rejects := rejects + 1;
END_IF;

c_parts(CU := eye_rise.Q AND NOT reject, RESET := reset, PV := 4);
IF c_parts.Q THEN
    batch_done := TRUE;
ELSIF reset THEN
    batch_done := FALSE;
END_IF;

IF ejector AND eye AND t_eject.ET > T#300ms THEN
    jam := TRUE;   (* part stuck in front of ejector *)
END_IF;
END_PROGRAM
