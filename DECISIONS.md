# Architectural Decisions Log

Decisions that must not be unknowingly regressed. Newest first.

## 2026-12-06: what the live API showed (read-only probes from the HA host)

**Monthly sensors count sessions by start date, not `/api/reports/monthly`.** The two
disagree: Feb 2026 is 411.49 kWh in the monthly report against 357.6 kWh for the 25
sessions that started in Feb; Nov 2025 is 140.04 against 152.91 for 7 sessions. The
daily report for 2026-02-03 is 51.51 kWh while the session ending that morning was
52.42 kWh, so the reports appear to count energy on the day it was delivered. The
sensors match the app's list of charges, not Indra's monthly report. Do not "fix" one to
the other without deciding which the user wants.

**`/api/telemetry/devices/{uid}/{start}/{end}` takes ISO 8601**, with or without `Z`
(both returned the same 336 samples for 6 hours on 2026-12-05); a date-only pair also
works; Unix seconds return 400. About one sample a minute.

**That telemetry is not kept long.** 2024-08-12, 2025-06-01 and 2026-02-03 each returned
0 samples while 2026-12-05 returned 1,389. It cannot backfill hourly statistics, which
is why the import attributes session energy to its start hour (or to per-session
telemetry when that is not empty). A possible improvement is to rescale each day's hours
to `/api/reports/daily`, which does keep history; not done.

