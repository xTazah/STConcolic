(* Idle supervision that counts scan cycles in an INT. With a 10 ms task the counter
   overflows after 32767 cycles (5.5 min of idling); the "long idle" alarm then drops out
   and the statistics go negative. *)
PROGRAM IdleCounter
VAR_INPUT
    busy : BOOL;
END_VAR
VAR_OUTPUT
    long_idle : BOOL;
    stats_bad : BOOL;
END_VAR
VAR
    idle_ticks : INT;
    was_long   : BOOL;
END_VAR

IF busy THEN
    idle_ticks := 0;
    was_long := FALSE;
ELSE
    idle_ticks := idle_ticks + 1;
END_IF;
long_idle := idle_ticks > 18000;        (* 3 min at 10 ms *)
IF long_idle THEN
    was_long := TRUE;
ELSIF was_long AND NOT busy THEN
    stats_bad := TRUE;                  (* BUG: alarm dropped while still idle (INT overflow) *)
END_IF;
END_PROGRAM
