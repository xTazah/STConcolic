(* Pedestrian crossing with minimum green, yellow, all-red, walk and flashing phases. *)
PROGRAM PedCrossing
VAR_INPUT
    button : BOOL;
    night  : BOOL;
END_VAR
VAR_OUTPUT
    car_g, car_y, car_r : BOOL;
    walk, dont_walk     : BOOL;
END_VAR
VAR
    phase    : INT := 0;
    request  : BOOL;
    t_min_g  : TON;
    t_yellow : TON;
    t_allred : TON;
    t_walk   : TON;
    t_flash  : TON;
    blink    : TP;
    t_blink_gap : TON;
    btn_edge : R_TRIG;
    served   : INT;
END_VAR

btn_edge(CLK := button);
IF btn_edge.Q THEN
    request := TRUE;
END_IF;

t_min_g(IN := phase = 0, PT := T#30s);
t_yellow(IN := phase = 1, PT := T#3s);
t_allred(IN := phase = 2, PT := T#2s);
t_walk(IN := phase = 3, PT := T#15s);
t_flash(IN := phase = 4, PT := T#10s);
t_blink_gap(IN := (phase = 4 OR phase = 9) AND NOT blink.Q, PT := T#500ms);
blink(IN := t_blink_gap.Q, PT := T#500ms);

IF night AND phase = 0 AND NOT request THEN
    phase := 9;
END_IF;

CASE phase OF
0:  car_g := TRUE; car_y := FALSE; car_r := FALSE; walk := FALSE; dont_walk := TRUE;
    IF request AND t_min_g.Q THEN
        phase := 1;
    END_IF;
1:  car_g := FALSE; car_y := TRUE;
    IF t_yellow.Q THEN
        phase := 2;
    END_IF;
2:  car_y := FALSE; car_r := TRUE;
    IF t_allred.Q THEN
        phase := 3;
        request := FALSE;
    END_IF;
3:  walk := TRUE; dont_walk := FALSE;
    IF t_walk.Q THEN
        phase := 4;
    END_IF;
4:  walk := FALSE;
    dont_walk := blink.Q;
    IF t_flash.Q THEN
        phase := 0;
        served := served + 1;
        IF request THEN
            served := served + 100;  (* pressed again while flashing *)
        END_IF;
    END_IF;
9:  car_g := FALSE; car_r := FALSE; car_y := blink.Q;
    IF NOT night OR request THEN
        phase := 1;
    END_IF;
END_CASE;
END_PROGRAM
