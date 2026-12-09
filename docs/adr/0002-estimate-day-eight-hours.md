# An estimate day is eight hours; a capacity day stays nine

**Status:** accepted (2026-12-09)

Developers plan in days and half-days, but intake only accepted hours and the
capacity model fixes a day at nine hours. Taking a half-day as the arithmetic
half of nine (4.5h) contradicts what the team means by "نیم‌روز", and taking it
as four while keeping a nine-hour day makes the units non-linear (two half-days
would not equal one day). We decided that **a task estimate day is eight hours**
— a full day 8h, a half day 4h, a quarter 2h, 1.5 days 12h, all landing on the
existing 0.5-hour step with no rounding — while the **capacity day stays nine
hours**. The missing hour is daily overhead (breaks, ceremonies, context
switching) that capacity assumes but no task may claim.

Day and half-day are therefore *input units only*: they are parsed
deterministically into hours at intake, peer requests, counter-offers, ad-hoc
tasks and remaining estimates, and never stored, re-rendered or re-derived.
Hours remain the only arithmetic unit in the Draft, Jira markers, capacity
tables and carry.

Leave stays separate: a declared short day is stated in hours off the
nine-hour capacity day, so a half-day of leave is 4.5h while a half-day of work
is 4h. The two numbers differ on purpose, and the copy says why.

## Considered options

- **9h day, 4.5h half day (arithmetic)** — rejected: internally clean, but it
  redefines what the team says and makes a quarter day 2.25h, off the step.
- **9h day, 4h half, 2h quarter, 13h for 1.5 days (non-linear)** — rejected:
  keeps the intuitive half but breaks day arithmetic, so two half-days no
  longer equal one day and every sum must remember the exception.
- **Hours only, no day unit** — rejected: it ignores how the team actually
  thinks and was the original complaint behind this effort.
- **Rounding a day conversion to the nearest half hour** — rejected: it hides
  a wrong input instead of teaching the accepted forms.

## Consequences

- `capacity.estimate_hours_per_day: 8` joins the capacity block, validated as a
  positive 0.5 multiple no greater than `hours_per_day`; v2 pins it the way the
  nine-hour day is pinned, and the config work owns its lifecycle later.
- One parser converts units in tasklib; the agent never does the arithmetic,
  and a rejection names the accepted forms.
- A plan of four full-day tasks in a five-day sprint reads as 32h against 36h
  capacity — 89% utilisation, visible slack rather than a hidden fudge.
- Stored Drafts need no migration: they already hold hours, and only new
  entries can arrive in days.
- `GLOSSARY.md` gains *Estimate day*, *Capacity day* and *Half day*, the last
  naming the leave collision explicitly.
