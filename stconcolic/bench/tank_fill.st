(* Batch tank: fill -> settle -> drain, with fill timeout alarm.
   Typical PLC idiom: state machine whose transitions wait on timers. *)
PROGRAM TankFill
VAR_INPUT
    start   : BOOL;
    stop    : BOOL;
    level   : INT;      (* 0..1000 *)
END_VAR
VAR_OUTPUT
    valve_in  : BOOL;
    valve_out : BOOL;
    alarm     : BOOL;
END_VAR
VAR
    state      : INT := 0;
    batches    : INT := 0;
    t_fill     : TON;
    t_settle   : TON;
    t_drain    : TON;
    overflow   : BOOL;
END_VAR

t_fill(IN := state = 1, PT := T#60s);
t_settle(IN := state = 2, PT := T#30s);
t_drain(IN := state = 3, PT := T#20s);

IF stop THEN
    state := 0;
END_IF;

CASE state OF
0:  valve_in := FALSE; valve_out := FALSE;
    IF start AND NOT alarm THEN
        state := 1;
    END_IF;
1:  valve_in := TRUE;
    IF level >= 900 THEN
        state := 2;
    ELSIF t_fill.Q THEN
        alarm := TRUE;          (* fill timeout: inflow too slow *)
        state := 9;
    END_IF;
2:  valve_in := FALSE;
    IF t_settle.Q THEN
        IF level > 950 THEN
            overflow := TRUE;   (* deep corner case: level rose during settling *)
        END_IF;
        state := 3;
    END_IF;
3:  valve_out := TRUE;
    IF t_drain.Q AND level < 50 THEN
        valve_out := FALSE;
        batches := batches + 1;
        state := 0;
    ELSIF t_drain.Q THEN
        alarm := TRUE;          (* drain blocked *)
        state := 9;
    END_IF;
9:  valve_in := FALSE; valve_out := FALSE;
    IF NOT stop AND start AND level < 10 THEN
        alarm := FALSE;
        state := 0;
    END_IF;
END_CASE;
END_PROGRAM
