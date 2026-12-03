(* Energy meter: integrates power (kW) into kWh in REAL using the measured cycle time, and
   switches the tariff tier at 10,000 kWh. Uses the ms clock like the OSCAT integrators. *)
PROGRAM EnergyMeter
VAR_INPUT
    power_kw : REAL;       (* 0 .. 200 *)
    enable   : BOOL;
END_VAR
VAR_OUTPUT
    energy_kwh : REAL;
    tier2      : BOOL;
    tier3      : BOOL;
END_VAR
VAR
    tx, last : DWORD;
    init     : BOOL;
    p        : REAL;
END_VAR

tx := T_PLC_MS();
IF NOT init THEN
    init := TRUE;
    last := tx;
END_IF;
p := LIMIT(0.0, power_kw, 200.0);
IF enable THEN
    energy_kwh := energy_kwh + p * DWORD_TO_REAL(tx - last) / 3600000.0;
END_IF;
last := tx;
tier2 := energy_kwh >= 1000.0;
IF energy_kwh >= 10000.0 THEN
    tier3 := TRUE;
END_IF;
END_PROGRAM
