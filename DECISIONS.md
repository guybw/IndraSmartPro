# Architectural Decisions Log

Decisions that must not be unknowingly regressed. Newest first.

## 2026-12-07: fixes from the review of layers 03-07

A cloud review of layers 03-07 raised 8 findings. All 8 were still present at layer 15 (checked by
reading the code). Anthony approved fixing 1-5 on 2026-12-07, then changed 4 the same day (below). Each fix has a test that failed first.

1. **An in-progress session no longer hides the rest of the range.** If a record fails to parse
   and its `end` is null, `SessionHistory._async_fetch` logs it at debug level and skips it. Before
   this, the month sensors went unavailable for the whole of a charge. A finished record that fails
   to parse still raises, so a real format change stays loud.
2. **`get_sessions` and `import_statistics` renew a rejected token once before asking for a new
   login.** They now use `command_services.async_run_with_token_refresh`, the same as the charger
   commands. A token Indra will not renew starts reauth. For the import that error is the new key
   `statistics_auth_failed`; it used to be reported as `statistics_api_error`. A retried import
   reruns from the start, which is safe because an import rewrites the same rows.
3. **Each account has its own caches**: `indra_sessions.<entry id>` and
   `indra_daily_reports.<entry id>`. Setup deletes the old shared `indra_sessions` and
   `indra_daily_reports` files. They are caches, so the first read after upgrading downloads the
   history again (one call per session).
4. **Not fixed as asked; the default changed instead.** The review asked for an explicit
   `start_date` to be clamped to 2024-01-01, the floor of the default window. That floor came from
   a code comment ("history does not go back further than this") with no measurement behind it;
   the recorded account's earliest session is 2024-08. A clamp would silently drop older history,
   and so did the default window for any charger older than 36 months. Anthony, 2026-12-07:
   "set the default to when indra company first started". An import without a start date now
   reads from 2013-10-21, Indra Renewable Technologies Ltd's incorporation date (Companies House
   08740976). An explicit start date is used as given. Cost: the default import reads about 160
   monthly indexes instead of 37, on every run; indexes are not cached, only session records.
5. **Statistic ids are lowercase whatever case Indra sends uids in.** Home Assistant rejects
   uppercase ids. On the live install, 1 of 1 `indra:` statistic id was already lowercase
   (2026-12-07, websocket `recorder/list_statistic_ids`, 263 ids in all), so it keeps its id.

**Deferred to follow-up work (not built):**

6. Telemetry is fetched again on every import. There is no cache for it.
7. `_async_sum_before` searches from 1970. A bounded query, or one for the last row, would be
   cheaper.
8. `IndraMonthSensor` duplicates `IndraEntity`. Making `IndraEntity` generic would remove the copy.
9. Found while fixing 3: the coordinator's `indra_session_baselines` Store (`coordinator.py`) is
   also shared by every account. With two accounts loaded, each one overwrites the other's save.

## 2026-12-07: reconfigure logs in again for the same account only

Decided by Anthony on 2026-12-07 ("1 reconfigure step is best"), in place of a repair issue.

**Reconfigure is a reauth the user starts.** It sends a new magic link, reuses the verify
step, and replaces the token and mobile key. That covers a login the user wants to replace
while it still works (for example, after logging out of the Indra app), which reauth cannot
reach because it only starts when a refresh is refused.

**The email must be the entry's own.** The entry's unique id is the email, so a different
email is a different account: it aborts with `wrong_account` before any link is sent, and
the user adds the account as a new entry. Letting reconfigure move an entry to another
account would keep entity ids and statistics that describe a different charger.

**No repair issue for an expired login.** Reauth already puts a prompt in Devices &
Services, and the Connected sensor shows the outage; a repair issue would say the same
thing a third time. `repair-issues` stays exempt.

## 2026-12-07: the integration is type checked strictly

**`python -m mypy` (config in `mypy.ini`) must pass with no ignores.** It checks
`custom_components/indra` with `strict = true` plus `warn_unreachable` and the error
codes Home Assistant core enables for its strict-typing modules, and runs in CI after the
tests. mypy is pinned in `requirements_test.txt`.

- **JSON is `Any`, and is given a type where it is read**: an annotated local
  (`devices: list[dict[str, Any]] = response.json()`) states the shape each endpoint
  returns. This documents what the code assumes; it checks nothing at runtime. The
  coordinator's `MALFORMED_RESPONSE_ERRORS` is still what turns a wrong shape into a
  failed poll.
- Two behaviours changed to make the types true, each with a test: a charger listed
  without a `deviceUID` now fails the poll (KeyError, a malformed response) instead of
  making requests for `/None`; and a session index entry whose `id` is not text is
  refused (`index entry has no id`) instead of failing later on the UUID check.
- `MonthDescription.last_reset` was renamed `month_start`: it shadowed
  `SensorEntityDescription.last_reset` (a datetime) with a callable. The sensor's own
  `last_reset` property was already overriding it, so nothing visible changed.
- The coordinator now passes `config_entry=entry` to `DataUpdateCoordinator` and
  declares it as `IndraConfigEntry`, instead of keeping its own `_entry`.

## 2026-12-07: the API client is async, on Home Assistant's shared web session

**`IndraApi` takes an `aiohttp.ClientSession` and every network method is a coroutine.**
Setup and the config flow pass `async_get_clientsession(hass)`; nothing
runs in the executor any more and `requests` is no longer used. Every request passes
`aiohttp.ClientTimeout(total=REQUEST_TIMEOUT)` (`tests/test_api.py` checks all of
them go through `_request` with it).

- **The body is read inside `_request`** and returned as a small `_Response`
  (status and text), so the connection goes back to the pool before any caller parses
  it. Status mapping, "not there" for 204/404, UUID checks before any request and error
  messages without URL, email or mobile key are unchanged and still tested over real
  HTTP on 127.0.0.1.
- **The Authorization header is built per request** from `jwt_token`, not stored on the
  session: the session is shared with the rest of Home Assistant, so it must carry no
  Indra state.
- A charger's six calls are now coroutines in one `asyncio.gather`. The shared session
  allows 100 connections per host (`MAXIMUM_CONNECTIONS_PER_HOST` in Home Assistant's
  `aiohttp_client`), so the earlier 10-connection `requests` pool limit no longer
  applies. Calls still in flight when one fails run to the end and are discarded, as
  before.

## 2026-12-07: monthly report sensors sit beside the session ones

**Both monthly figures are shown, as separate sensors.** "Energy this/last month" stay
sums of sessions by local start date (the app's list of charges). "Report energy this/last
month" are `totals.energyKwh` from `/api/reports/monthly`, which counts energy by delivery
day (Feb 2026: 411.49 kWh against 357.6 kWh by start date). Neither is "fixed" to the
other; the report sensors carry `counts_energy_by: delivery_day` so the difference is
visible in the UI.

- The history coordinator reads both reports on its 30-minute poll. A report failure or a
  malformed report makes only the two report sensors unavailable (`reports_read`): the
  session totals were read without error, and the report must not take them down. A
  session failure still makes all four unavailable. A missing report (404/204) is `None`,
  shown as unknown.
- The report is account-wide, so the pair is created on one charger only, not per
  charger: a copy per charger would invite adding the copies together. It is the charger
  with the lowest uid, not the first in `/api/devices`, so a change in Indra's order does
  not create new entities and orphan the old ones' statistics. Adding a charger with a
  lower uid would still move them; not handled.
- Not cached: two calls per poll, and the current month changes.

## 2026-12-07: statistics import totals follow `/api/reports/daily`

**Each local day's imported hours add up to that day's daily report.** The session
attribution (start hour, or per-session telemetry) still decides the shape inside a day;
`statistics.scale_to_daily_reports` then scales every hour of the day, on every charger,
by `report / session total`. Why: the daily report keeps history and counts energy on the
day it was delivered (2026-02-03: 51.51 kWh against the 52.42 kWh session ending that
morning), so the import's total over a month now agrees with Indra's reports rather than
with the sessions-by-start-date sensors. The monthly sensors are unchanged; the two
figures are meant to differ.

- **A day with report energy and no session hours** puts it in the UTC hour holding local
  noon (`LOCAL_NOON`), on the account's only charger. This is a judgement, not a
  measurement: the hour it was drawn is unknown, and noon is the middle of the day, not
  a guess at charging time. With more than one charger the energy is left out, since
  the report is account-wide and cannot say which charger drew it.
- **A day the report is missing for** (`None`: 404 or 204) keeps the session
  attribution. A day reporting 0 kWh scales that day's hours to 0.
- **Today is never read or scaled.** Its report is still growing and its noon may be in
  the future; the next import rewrites it.
- **Reports are cached** in their own Store (`indra_daily_reports`, `reports.py`) for days
  more than 2 days old, so a re-import over 800+ days fetches two reports. A missing
  report is cached only once the day is more than 30 days old
  (`REPORT_MISSING_FINAL_AFTER`): a charger that uploads late can still get its day filed,
  and a re-import refetches at most about 30 missing days. The 30 is a judgement, not a
  measurement. Days read before an API failure stay cached. A separate Store from
  `indra_sessions`, because two writers to one Store would overwrite each other's key.
- A malformed report raises ValueError (`statistics_malformed_response`) rather than
  counting as missing, matching how malformed sessions are handled.

Verified by `tests/test_statistics.py` (scaling, missing report, report-only day, both
2026 London clock changes, later-start idempotency with reports) against fakes; not yet
measured against the live API.

## 2026-12-07: stale chargers, translation keys and opt-in sensors

**A poll that returns no chargers removes no devices.** Each poll removes the device of
any charger `/api/devices` no longer lists, but an empty list is ignored: setup requires
a charger, so an empty list is likelier an Indra glitch, and entities are created only at
setup, so removing the devices would lose every entity until a reload. A user can remove
such a device by hand (`async_remove_config_entry_device` allows it for any charger the
last poll did not return).

**An entity's translation key is its unique-id key** (`entity.py`). Its name comes from
`strings.json` and its icon from `icons.json` by that key. Renaming a key changes the
unique id too, which orphans the existing entity, so treat keys as fixed.

**Grid frequency and charger temperature are disabled by default.** The default applies
only to entities with no registry entry, so installs from before 1.2.0 keep them enabled.

## 2026-12-07: switch commands raise instead of logging

**A failed boost, lock or solar command now fails the action.** The switch still shows the
requested state at once and reverts it, but then raises `HomeAssistantError` with a
translation key, so an automation or the UI sees the failure instead of a log line. A 401
from a switch command now raises `IndraAuthError` (as session commands already did); the
switch renews the token once and resends, and starts reauth only if Indra will not renew it.

**A switch command that cannot be sent or is not answered raises `IndraApiError`**
(`api._command`), not `False`. After a timeout the charger may have carried the command
out, so reporting it as refused (`switch_command_refused`) could be false; the action
fails with `switch_command_api_error`, which says to check the charger. Session commands
(pause, resume, interrupt) still return `False` on a transport failure; not changed here.

## 2026-12-07: the deploy script is tested against a fake ssh, never a host

`scripts/deploy_to_ha.sh` sends its remote half as `sh -c '<script>'`, so it does not
depend on the add-on's login shell (bash or zsh). The remote half reads
`INDRA_CONFIG_DIR`, defaulting to `/config`; ssh does not forward it, so on a real host
it is always `/config`. It exists so `tests/test_deploy_script.py` can run the remote
half locally, through a fake `ssh` and `ha` first on `PATH`, against a temporary
directory. Only a deploy refuses a dirty tree: rollback uploads nothing, and blocking it
on an unrelated edit would get in the way when it is needed most. Untracked files do
not count as dirty: `git archive HEAD` never ships them. The script has not
yet been run against the live host.

## 2026-12-07: setup does not wait for the history; per-charger calls run together

Setup on the live Pi took about 5 minutes. It waited for the charger's first poll (six
calls per charger, one after another, each allowed `REQUEST_TIMEOUT` = 30 s) and then
for the monthly history (an index call per month plus one call per session).

**The history's first read is a background task** (`entry.async_create_background_task`).
The entry reaches LOADED once the charger poll is done; "Energy this month" and "Energy
last month" are unavailable until the history read finishes. Do not move it back in
front of the platform setup to "avoid unavailable sensors": that is the 5 minutes.

**A charger's six calls, and the chargers themselves, run at the same time**
(`asyncio.gather` of executor jobs). A poll now takes as long as its slowest call, not
the sum. Errors are unchanged: the first exception from the gather reaches
`_async_update_data`, which still refreshes a rejected token once and polls again, and
maps API and malformed-response errors to `UpdateFailed`. Calls still in flight when one
fails finish in their threads and are discarded. All calls share one `requests.Session`;
its connection pool is thread-safe and allows 10 connections per host, more than one
charger's six. `tests/test_setup_speed.py` proves the overlap with a barrier that only
opens once every call has started.

The 5 minutes is the user's observation, not a timed measurement; neither change has
been timed on the Pi yet.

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
telemetry when that is not empty). Each day is now rescaled to `/api/reports/daily`,
which does keep history (2026-12-07 entry).

## 2026-12-06: statistics import window and default start date

**The import window is a set of hours, not a set of sessions.** `indra.import_statistics`
writes every hour from its start date on and nothing before it, whichever session the
energy came from. It reads sessions that started up to 31 days before the start date
(`SESSION_LOOKBACK`), because their telemetry can put energy inside the window. It
rewrites every stored row in the window, including hours that no longer have energy.

Why: when it worked by session, a re-import from a later date dropped energy that an
earlier session drew inside the window and left the old row in place, so the total fell
short. Energy drawn before the window was moved into its first hour, so it was counted
twice. `tests/test_statistics.py` checks that a later re-import gives the same rows as a
full import.

The 31 days is a judgement, not a measurement. No session's telemetry has been seen with
data yet.

**The default start is not found by walking back through the index.** The original brief
asked for a walk back that stops after 3 empty months. The real session fixture has gaps
of 8 months (2025-02 to 2025-09) and 7 months (2026-05 to 2026-11), so that rule would
have imported one session out of 197. The default is the first day of the month 35
months back, but never before 2024-01-01. The import reads every month's index in the
window either way, so walking back would only repeat those calls.

## 2026-12-06: one config-entry lookup for account-wide actions

`get_sessions` and `import_statistics` both choose a config entry through
`entry_lookup.loaded_indra_entry`. Its exception keys are `no_loaded_entries`,
`multiple_entries`, `entry_not_found` and `entry_not_loaded`. The history branch
originally had its own three keys with the same meanings. They were dropped, and the
history tests changed to match, so there is one message per case.

## 2026-12-06: recorder is a dependency; most tests mark it loaded

`manifest.json` depends on `recorder` because the statistics import writes external
statistics. Tests that do not request `recorder_mock` add `recorder` to
`hass.config.components` (`tests/conftest.py`, `recorder_counted_as_loaded`) rather than
starting a database. Home Assistant's own tests do the same. Statistics tests use a real
in-memory recorder.

`hacs.json` requires Home Assistant 2026.8.0. The statistics module uses
`StatisticMeanType` and `unit_class`, and `services.py` imports it at load time, so older
releases cannot load the integration.
