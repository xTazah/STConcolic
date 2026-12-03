# Reporting the CLK_PULSE counter overflow to OSCAT

## Is it really a bug?

Mostly yes, as an undocumented and almost certainly unintended behaviour. The code
(`CLK_PULSE`, rev 1.2, 16 Feb 2011, OSCAT BASIC 3.3x):

```
RUN := CNT < N;
...
ELSIF (cnt < N OR N = 0) AND tx - tn >= TIME_TO_DWORD(PT) THEN   (* generate a pulse *)
    CNT := CNT + 1;
```

In endless mode (`N = 0`) `CNT` (an `INT`) is incremented on every pulse without a bound.
After 32,767 pulses it wraps to -32,768. Consequences:

- `CNT` becomes negative. The documentation says "CNT counts the generated pulses".
- `RUN := CNT < N` = `CNT < 0` switches to TRUE for the next 32,768 pulses, then back to
  FALSE when `CNT` passes 0, and so on. Nothing at the inputs changed.
- The pulses on `Q` themselves are not affected.

When it happens: after 32,767 pulses, so 5.5 minutes at the documented minimum period of
10 ms, 9.1 h at `PT := T#1s`, 273 h at `PT := T#30s`.

What the documentation says (oscat-basic docs, CLK_PULSE): "N = 0 generates an endless
pulse train. The maximum number of pulses is limited to 32767." One can read the last
sentence as covering this case, so expect the maintainers to possibly say "documented
limitation". The `RUN` flip is still hard to defend. A second, smaller inconsistency: the
documentation says `RUN = TRUE` shows that the generator is still producing pulses, but in
endless mode `RUN` is FALSE all the time (before the wrap).

How sure are we: the interpreter reproduces it cycle by cycle without any acceleration
(PT = 10 ms: `CNT` = -32,768 in cycle 32,769, `RUN` TRUE from cycle 32,770), and our
interpreter matched TwinCAT in 308 of 309 replayed tests, including INT wrap-around. The
cheapest independent check is 6 minutes on your TwinCAT runtime (below). Do that before
reporting.

## Check on TwinCAT first (about 6 minutes)

```
PROGRAM PRG_ClkPulseCheck
VAR
    fbClk    : CLK_PULSE;      (* from the OSCAT BASIC library you use *)
    nMinCnt  : INT := 32767;
    nRunTrue : UDINT;          (* number of cycles with RUN = TRUE *)
END_VAR
fbClk(PT := T#10MS, N := 0, RST := FALSE);
IF fbClk.CNT < nMinCnt THEN nMinCnt := fbClk.CNT; END_IF;
IF fbClk.RUN THEN nRunTrue := nRunTrue + 1; END_IF;
```

Call it from a 10 ms task. After about 5.5 minutes `nMinCnt` should be -32768 and
`nRunTrue` should start counting. If you use the TwinCAT port (TcOscatBasic) or OSCAT
BASIC 3.36, also check that their CLK_PULSE still has this code (rev 1.2); the version we
analysed is the one in github.com/PLC-lang/oscat.

## Proposed fix

Minimal, keeps all documented behaviour (`CNT` counts up to 32,767 and stays there in
endless mode; with N > 0, `CNT < N <= 32767`, so nothing changes):

```
ELSIF (cnt < N OR N = 0) AND tx - tn >= TIME_TO_DWORD(PT) THEN
    IF CNT < 32767 THEN CNT := CNT + 1; END_IF;     (* do not wrap in endless mode *)
    Q := TRUE;
    tn := tn + TIME_TO_DWORD(PT);
```

Checked in our interpreter: same number of pulses over 70,000 cycles, `CNT` saturates at
32,767, `RUN` stays FALSE.

Optional, for the maintainers to decide (changes behaviour): `RUN := N = 0 OR CNT < N;`
so that `RUN` is TRUE in endless mode, as the documentation describes.

## Where to report

OSCAT moved to the Eclipse Foundation in 2026:

1. **Forum (recommended):** https://oscat.discourse.group/ (log in with GitHub). Post in
   the OSCAT Basic category. The forum is bilingual; English is fine.
2. **GitHub:** https://github.com/eclipse-oscat. The legacy archive (oscat-libs-archive) is
   read-only, so open an issue only in an active OSCAT Basic repository, if there is one.
   Otherwise use the forum.
3. Optionally the TwinCAT port https://github.com/mihaiginta/TcOscatBasic, if its code is
   the same (relevant for Beckhoff users).

## Report text (copy, adjust the version line)

**Title:** CLK_PULSE: CNT overflows in endless mode (N = 0) and RUN switches to TRUE after 32,767 pulses

**Library / version:** OSCAT BASIC 3.3x, CLK_PULSE rev 1.2 (16 Feb 2011). Observed on
TwinCAT 3 (*fill in version*).

**Description:** In endless mode (`N = 0`) `CNT` is incremented on every pulse without a
bound. After 32,767 pulses the `INT` wraps to -32,768. Because `RUN := CNT < N`, `RUN` then
becomes TRUE for the next 32,768 pulses, then FALSE again, and so on, while the inputs are
unchanged. With `PT := T#10ms` this happens after about 5.5 minutes; with `T#1s` after
9.1 hours.

**Expected:** `CNT` does not become negative (it counts the generated pulses), and `RUN`
does not change while the inputs are constant.

**Reproduce:** call `CLK_PULSE(PT := T#10MS, N := 0, RST := FALSE)` in a 10 ms task and watch
`CNT` and `RUN` after about 5.5 minutes (test program attached).

**Proposed fix:** saturate the counter, which keeps the behaviour for N > 0 unchanged:

```
IF CNT < 32767 THEN CNT := CNT + 1; END_IF;
```

Side note: the documentation says `RUN = TRUE` while the generator produces pulses, but in
endless mode `RUN` is always FALSE (`CNT < 0`). If that is not intended,
`RUN := N = 0 OR CNT < N;` would match the documentation.

**How it was found:** with an automated test generator for Structured Text that reasons
about long-running behaviour (research project).

## For the paper

After posting, change the sentence in `Paper_ICLR/main.tex` ("we have prepared a report
for the maintainers") to "we reported it to the maintainers", and add the link or the date.
For a double-blind submission, do not link the post (it carries your name).
