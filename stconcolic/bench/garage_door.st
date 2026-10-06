(* Garage door: travel timeout, obstruction reversal, auto-close and courtesy light. *)
PROGRAM GarageDoor
VAR_INPUT
    btn       : BOOL;
    lim_open  : BOOL;
    lim_close : BOOL;
    obstruct  : BOOL;
END_VAR
VAR_OUTPUT
    mot_up, mot_down, light, fault : BOOL;
END_VAR
VAR
    st        : INT := 0;    (* 0 closed, 1 opening, 2 open, 3 closing, 4 stopped, 9 fault *)
    btn_r     : R_TRIG;
    t_travel  : TON;
    t_auto    : TON;
    t_light   : TOF;
    reversals : INT;
END_VAR

btn_r(CLK := btn);
t_travel(IN := st = 1 OR st = 3, PT := T#25s);
t_auto(IN := st = 2 AND NOT obstruct, PT := T#5m);
t_light(IN := st = 1 OR st = 3, PT := T#3m);
light := t_light.Q;

IF t_travel.Q THEN
    st := 9;
END_IF;

CASE st OF
0:  IF btn_r.Q THEN st := 1; END_IF;
1:  IF lim_open THEN st := 2;
    ELSIF btn_r.Q THEN st := 4;
    END_IF;
2:  IF btn_r.Q OR t_auto.Q THEN st := 3; END_IF;
3:  IF obstruct THEN
        st := 1;
        reversals := reversals + 1;
    ELSIF lim_close THEN st := 0;
    ELSIF btn_r.Q THEN st := 4;
    END_IF;
4:  IF btn_r.Q THEN st := 3; END_IF;
9:  IF btn_r.Q AND lim_close THEN st := 0; END_IF;
END_CASE;

mot_up := st = 1;
mot_down := st = 3;
fault := st = 9;

IF reversals >= 2 AND t_auto.Q THEN
    reversals := 0;   (* auto-close succeeded after repeated obstruction *)
END_IF;
IF light AND st = 0 AND t_light.ET > T#2m THEN
    light := FALSE;   (* deep: light still on long after closing *)
END_IF;
END_PROGRAM
