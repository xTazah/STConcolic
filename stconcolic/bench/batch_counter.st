(* Control benchmark WITHOUT long timers: depth comes from counting edges, not from time.
   Acceleration is not expected to help here; included to measure overhead/fairness. *)
PROGRAM BatchCounter
VAR_INPUT
    pulse : BOOL;
    mode  : INT;
    clear : BOOL;
END_VAR
VAR_OUTPUT
    full, warn : BOOL;
END_VAR
VAR
    cnt   : CTU;
    edge  : R_TRIG;
    total : INT;
    t_settle : TON;
END_VAR

edge(CLK := pulse);
cnt(CU := pulse AND mode = 2, RESET := clear, PV := 6);
IF edge.Q THEN
    total := total + 1;
END_IF;
full := cnt.Q;
t_settle(IN := full, PT := T#500ms);
IF cnt.CV >= 3 AND mode = 7 THEN
    warn := TRUE;
ELSIF full AND t_settle.Q AND total > 8 THEN
    warn := FALSE;
    total := 0;
END_IF;
END_PROGRAM
