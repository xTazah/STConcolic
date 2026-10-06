(* Request/acknowledge supervision with an *absolute* deadline (a common anti-pattern).
   deadline := now + 5000 wraps around when a request arrives within 5 s before the 32-bit
   millisecond clock overflows (every 49.7 days of uptime); the supervision then raises a
   spurious timeout immediately. The correct idiom is (now - start) >= timeout. *)
PROGRAM DeadlineTimeout
VAR_INPUT
    req  : BOOL;
    done : BOOL;
END_VAR
VAR_OUTPUT
    busy          : BOOL;
    timeout_alarm : BOOL;
    spurious      : BOOL;
END_VAR
VAR
    state    : INT := 0;
    now      : DWORD;
    start    : DWORD;
    deadline : DWORD;
END_VAR

now := T_PLC_MS();
CASE state OF
0:  busy := FALSE;
    IF req THEN
        start := now;
        deadline := now + 5000;
        state := 1;
    END_IF;
1:  busy := TRUE;
    IF done THEN
        state := 0;
    ELSIF now >= deadline THEN
        timeout_alarm := TRUE;
        IF now - start < 5000 THEN
            spurious := TRUE;        (* BUG: timeout raised before 5 s have elapsed *)
        END_IF;
        state := 2;
    END_IF;
2:  busy := FALSE;
    IF NOT req THEN
        timeout_alarm := FALSE;
        state := 0;
    END_IF;
END_CASE;
END_PROGRAM
