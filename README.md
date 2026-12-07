# Indra Smart PRO - Home Assistant Integration

[![Open your Home Assistant instance and start setting up a new integration.](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=indra)

A custom Home Assistant integration for the **Indra Smart PRO** EV charger (7.4kW home charger).

Also works with chargers previously branded as **Kaluza**, **ChargedEV**, or **Indra Smart**.

## About the Indra Smart PRO

The [Indra Smart PRO](https://www.indra.co.uk/product/smart-pro/) is a 7.4kW single-phase smart EV charger made by Indra Renewable Technologies Ltd, a British manufacturer. Key features include:

- **7.4kW / 32A** single-phase charging (charge 60kWh in under 9 hours)
- **Solar integration** - charge using excess solar power without additional hardware
- **Smart tariff support** - integrates with thousands of electricity tariffs
- **Type 2 connector** - compatible with all current UK EVs
- **IP65 rated** - suitable for outdoor installation
- **Wi-Fi connected** with optional Ethernet/4G

This integration brings your Indra charger into Home Assistant for local monitoring and control.

## Features

### Controls
- **Boost Charging** - Start/stop boost charging on demand
- **Lock Charger** - Lock/unlock the charger remotely
- **Solar Matching** - Enable/disable solar matching mode

### Sensors
- **Charger Mode** - Current mode (IDLE, BOOST, CHARGING, SOLAR)
- **Charger State** - Raw cable state reported by the API (e.g. `charging`, `notCharging`, `connected`, `disabled`, `unplugged`)
- **Charging Power** - Real-time charging power (kW)
- **Charging Current** - Current draw (A)
- **Voltage** - Mains voltage (V)
- **Temperature** - Charger temperature (°C). Disabled by default on new installs; enable it from the entity settings.
- **Current Session Energy** - Energy added since the car was plugged in (kWh)
- **Last Session Energy** - Energy from the last completed charging session (kWh)
- **Total Energy** - Lifetime energy delivered (kWh)
- **Grid Power (CT Clamp)** - Total grid import power (kW)
- **Charging Schedule** - Active schedule name with start/end times, days, and target as attributes
- **Energy this month**: kWh charged in sessions that started this calendar month (Home Assistant's time zone). Resets on the 1st, so it works as a monthly total in statistics. Attributes: `session_count`, `energy_kwh_by_charge_owner`.
- **Energy last month**: the same total for the previous calendar month.
- **Report energy this month** and **Report energy last month**: the account's total from Indra's monthly report. The report counts energy on the day it was delivered, so a session that runs past midnight on the last day of a month is split between the two months; the attribute `counts_energy_by: delivery_day` says so. These figures differ from the session-based ones above whenever a session crosses a month boundary. They cover the whole account, so with more than one charger they appear on one charger only (the one with the lowest ID). Unknown if Indra has no report for the month, and unavailable while the report cannot be read; the session-based sensors stay available then.

### Binary Sensors
- **Charging** - Whether the charger is actively charging
- **Cable Connected** - Whether a cable is plugged in

### Diagnostic Sensors
- **Connected** - Charger online status
- **Supply Issue** / **Charge Interrupted** / **Device Fault** / **Low Current Warning** - Fault indicators
- **Boost Active** / **Locked** / **Grid Frequency** - Additional status info. Grid Frequency is disabled by default on new installs.

## Installation

### Marketplace (Recommended)
Home Assistant 2026.11 and later include the Marketplace, which replaces HACS:
1. Go to **Settings** → **Marketplace**
2. Search for "**Indra EV Charger**" and install it
3. **Restart Home Assistant** (required!)

On Home Assistant 2026.10 or older, search for it in HACS the same way, then download and restart.

If the search doesn't find it, add `https://github.com/guybw/IndraSmartPro` as a **custom repository** (type: **Integration**) first, then search again.

### Manual Installation
1. Copy the `custom_components/indra` folder to your Home Assistant `config/custom_components/` directory
2. **Restart Home Assistant** (required!)

> **Important:** You must restart Home Assistant after installation for the integration to appear.

### Deploying from a checkout (developers)
`scripts/deploy_to_ha.sh` installs the committed integration on a Home Assistant OS host through the SSH add-on, which must be installed and reachable with your key or password:

```bash
scripts/deploy_to_ha.sh root@homeassistant.local 22222   # deploy HEAD
scripts/deploy_to_ha.sh --rollback root@homeassistant.local 22222
```

Both the host and the SSH add-on's port are required. A deploy:

1. refuses to run if tracked files have uncommitted changes, because it ships `HEAD`, not your files (untracked files are ignored, since they are never shipped);
2. copies the installed `/config/custom_components/indra` to `/config/indra-backup-<version>-<UTC time>`;
3. unpacks `git archive HEAD custom_components/indra` into a staging folder and stops if it has no `manifest.json`;
4. swaps it in and runs `ha core check`, putting the backup back if the check fails;
5. runs `ha core restart`.

`--rollback` puts the newest backup back and restarts; it uploads nothing, so it also runs with uncommitted changes. Backups are never deleted; remove old `indra-backup-*` folders yourself.

## Configuration

Click the "Add Integration" badge above to jump straight to setup, or do it manually:
1. Go to **Settings** → **Devices & Services** → **Add Integration**
2. Search for "**Indra**"
3. Enter your Indra account email address
4. Check your email and click the magic link from Indra
5. Return to Home Assistant and click **Submit**

The integration uses Indra's magic link authentication (passwordless). Your JWT token is stored locally and will be automatically refreshed when needed.

If the token can't be refreshed (for example, Home Assistant was offline for longer than the 30 days a token lasts), Home Assistant asks you to log in again under **Settings** → **Devices & Services**. Follow the prompt to get a new magic link for the same email; your entities and history are kept.

To log in again before that happens (for example, after logging out of the Indra app), open the Indra entry in **Settings** → **Devices & Services**, choose **Reconfigure**, and follow the same magic link steps. It only accepts the entry's own email; to use another Indra account, add the integration again.

### Options
After setup, you can configure:
- **Update interval** - How often to poll for updates (30-300 seconds, default 60)

## How data updates

All data comes from Indra's cloud, not from the charger on your network. Home Assistant asks the cloud for the charger's state every 60 seconds by default (set it between 30 and 300 seconds under **Options**). A change made in the Indra app, or on the charger itself, shows up on the next poll.

- **Switches** (boost, lock, solar) show the new state as soon as you flip them. The charger's own report confirms it on the next poll. If Indra does not accept the command, the switch goes back to its previous state and the action fails with an error saying why.
- **Monthly energy sensors** read Indra's session history every 30 minutes, so a finished session can take up to 30 minutes to count.
- **Long-term statistics** change only when you run `indra.import_statistics`.
- **The login token** is renewed automatically a week before it expires.

## Removing the integration

1. Go to **Settings** → **Devices & Services** → **Indra EV Charger**.
2. Open the three-dot menu next to your account and choose **Delete**.
3. To remove the code as well, uninstall it from the Marketplace or HACS, or delete `config/custom_components/indra`, then restart Home Assistant.

Deleting the integration removes its devices and entities. These stay behind:

- **`.storage/indra_sessions.<entry id>`**: the cached charging history (finished sessions, so they are not downloaded again), one file per account.
- **`.storage/indra_daily_reports.<entry id>`**: the cached daily energy reports the statistics import scales to, one file per account.
- **`.storage/indra_session_baselines`**: the energy reading at plug-in, used for **Current Session Energy**.
- **Imported statistics** (`indra:charging_energy_<charger id>`), and their place in the Energy dashboard.

They do no harm and are reused if you set the integration up again. To get rid of them:

- Stop Home Assistant, delete the three files from `config/.storage/`, then start it again.
- Remove the statistic from **Settings** → **Dashboards** → **Energy** if you added it there. Then open **Developer Tools** → **Statistics**, search for `indra:charging_energy`, and delete it if Home Assistant offers a fix for it. If it does not, the recorder's `recorder/clear_statistics` WebSocket command removes a statistic by id.

## Use cases

- **Know what each charge cost.** Get a notification with the kWh of every session as it ends, or a monthly total to check against your energy bill.
- **Charge from solar.** Turn on solar matching from an automation when the forecast is good, or watch the grid power sensor to see how much the car draws from the grid.
- **Keep the charger locked.** Lock it at night or when everyone is away, and unlock it when you get home.
- **Fit charging around the house.** Pause the session in progress while a big appliance runs, and resume it afterwards.
- **See charging history in the Energy dashboard** by importing your sessions as statistics.

## Actions

The integration adds five actions. Find them under **Developer Tools** → **Actions**, or call them from an automation or script.

### `indra.get_sessions`

Lists the charging sessions that started between two dates, like the history view in the Indra app.

| Field | Required | Description |
|---|---|---|
| `start_date` | yes | First day to include (Home Assistant's time zone). |
| `end_date` | yes | Last day to include. The range can cover at most 1100 days. |
| `config_entry_id` | only with more than one Indra account | Which Indra account to read. |

The response has `sessions` (each with `id`, `device_uid`, `start`, `end`, `energy_kwh`, `energy_imported_kwh`, `energy_exported_kwh`, `range_miles`, `charge_owner`, `sub_totals` and `events`), `count`, `total_energy_kwh` and `energy_kwh_by_charge_owner`.

```yaml
action: indra.get_sessions
data:
  start_date: "2026-02-01"
  end_date: "2026-02-28"
response_variable: february
```

A session belongs to the day and month it started, and its energy is counted whole. Indra reports each session's total, not how much was charged on each day, so a session that runs past midnight or into the next month is not split.

Monthly totals and this action read Indra's session history. Finished sessions are stored locally and not downloaded again. The monthly sensors, including the report ones, update every 30 minutes.

### `indra.import_statistics`

Imports your finished charging sessions into Home Assistant's long-term statistics, so charging history shows in the Energy dashboard and in statistics graphs. Each charger gets one statistic, `indra:charging_energy_<charger id>` (named "Indra charging energy", in kWh). To show it in the Energy dashboard, add it as an individual device under **Settings** → **Dashboards** → **Energy**.

| Field | Required | Description |
|---|---|---|
| `start_date` | no | First day to import. By default the import starts on 21 October 2013, when Indra was founded, so it covers the charger's whole history. That reads one index per month since then, so the first import takes longer. |
| `config_entry_id` | only with more than one Indra account | Which Indra account to use. |

```yaml
action: indra.import_statistics
data:
  start_date: "2026-01-01"
```

Each session's energy is counted in the hour it started. If Indra has power readings for the session, the energy is split across the hours in proportion to the power drawn in each. It is never spread evenly over the time the car was plugged in, because a session can stay open for weeks.

Each day's total then comes from Indra's daily report, which counts energy on the day it was delivered. The hours on that day keep their shape but are scaled so they add up to the report. A day with report energy but no session goes into the hour holding noon. A day Indra has no report for keeps the session figures. Today is left unscaled until a later import, because its report is still growing. Past days' reports are stored locally, so a second import only downloads the last two days again. With more than one charger on the account, every charger's hours on a day are scaled by the same factor, and report energy on a day with no session is left out because it cannot be given to one charger.

An import covers the hours from its start date on. A session that started up to 31 days before that date still counts for the hours it drew power inside the import. Energy drawn before the start date is not imported. Sessions still in progress are skipped and picked up by the next import. Running the import again, from the same or a later date, gives the same figures and does not count anything twice. If Indra's power readings for a session change between imports, the hours are moved to match.

### `indra.pause_charging`, `indra.resume_charging` and `indra.interrupt_charging`

These act on a real charger, so they are actions only. No switch or automation sends them unless you call them.

| Action | What it does |
|---|---|
| `indra.pause_charging` | Pauses the charging session in progress on the chosen charger. |
| `indra.resume_charging` | Resumes the paused session on the chosen charger. |
| `indra.interrupt_charging` | Switches the session in progress to another mode until you clear it: `idle`, `charge`, `discharge`, `exportmatch`, `loadmatch` or `clear`. `charge` and `discharge` need `limit` (amps, up to 32); the other modes do not accept one. |

Each action takes `device_id`, the charger's Home Assistant device. If the charger has no session in progress, the action fails with "There is no charging session in progress on this charger".

```yaml
action: indra.pause_charging
data:
  device_id: <your charger's device id>
```

```yaml
action: indra.resume_charging
data:
  device_id: <your charger's device id>
```

```yaml
action: indra.interrupt_charging
data:
  device_id: <your charger's device id>
  mode: charge
  limit: 16
```

## Automation examples

Replace `notify.notify` with your own notification action, and `<your charger's device id>` with the charger's device id (pick the device in the automation editor's visual mode to fill it in).

### Tell me how much a session charged when it ends

Waits five minutes after the cable is unplugged, so Indra has time to close the session, then reports the most recent finished one.

```yaml
alias: Indra - charging session finished
triggers:
  - trigger: state
    entity_id: binary_sensor.indra_smart_pro_cable_connected
    from: "on"
    to: "off"
    for:
      minutes: 5
actions:
  - action: indra.get_sessions
    data:
      start_date: "{{ (now() - timedelta(days=7)).date() }}"
      end_date: "{{ now().date() }}"
    response_variable: recent
  - variables:
      finished: "{{ recent.sessions | selectattr('end') | list }}"
  - condition: template
    value_template: "{{ finished | count > 0 }}"
  - action: notify.notify
    data:
      message: "Charging finished: {{ (finished | last).energy_kwh }} kWh"
```

### Monthly summary

Sends last month's total on the 1st of each month.

```yaml
alias: Indra - monthly charging summary
triggers:
  - trigger: time
    at: "09:00:00"
conditions:
  - condition: template
    value_template: "{{ now().day == 1 }}"
actions:
  - action: indra.get_sessions
    data:
      start_date: "{{ (now().replace(day=1) - timedelta(days=1)).replace(day=1).date() }}"
      end_date: "{{ (now().replace(day=1) - timedelta(days=1)).date() }}"
    response_variable: month
  - action: notify.notify
    data:
      message: >-
        Last month: {{ month.count }} charges,
        {{ month.total_energy_kwh }} kWh.
```

### Pause charging while something big is running

Pauses the car while another appliance draws over 3 kW, and resumes it once the appliance finishes. Replace `sensor.oven_power` with your appliance's power sensor (in watts).

```yaml
alias: Indra - pause charging for the oven
triggers:
  - trigger: numeric_state
    entity_id: sensor.oven_power
    above: 3000
    id: busy
  - trigger: numeric_state
    entity_id: sensor.oven_power
    below: 3000
    for:
      minutes: 2
    id: done
actions:
  - choose:
      - conditions:
          - condition: trigger
            id: busy
          - condition: state
            entity_id: binary_sensor.indra_smart_pro_charging
            state: "on"
        sequence:
          - action: indra.pause_charging
            data:
              device_id: <your charger's device id>
      - conditions:
          - condition: trigger
            id: done
          - condition: state
            entity_id: binary_sensor.indra_smart_pro_cable_connected
            state: "on"
        sequence:
          - action: indra.resume_charging
            data:
              device_id: <your charger's device id>
```

## Troubleshooting

### Home Assistant asks me to log in again
Indra's login lasts 30 days and is renewed automatically. If Home Assistant could not renew it (for example, it was off for a month), it shows a prompt under **Settings** → **Devices & Services**. Follow it, click the magic link Indra emails you, and submit. Use the same email: a different email is a different Indra account.

### Entities are unavailable
The charger's entities go unavailable when a poll of Indra's cloud fails, and comes back on the next poll that works. If they stay unavailable, check whether the Indra app works; if it does not, the problem is on Indra's side. The log shows each failure once, and again when it recovers. The **Solar Matching** switch is also unavailable when the charger reports no solar status, and the monthly energy sensors when the charging history cannot be read.

### A switch flips back and shows an error
Indra did not accept the command, or could not be reached. Try again, or try the same thing in the Indra app. If the error says the login has expired, follow the log-in prompt above.

### Home Assistant is slow to start, or the integration retries setup
Setup waits for the first poll and for this month's and last month's charging history. Each request to Indra can take up to 30 seconds before it gives up. The first start after installing downloads every session in those two months; later starts use the copy kept in `.storage/indra_sessions.<entry id>`. If Indra cannot be reached, Home Assistant keeps retrying the setup in the background until it can.

### Energy totals differ from Indra's monthly report
The monthly sensors, `indra.get_sessions` and the imported statistics add up the sessions that started in each month, like the list of charges in the Indra app. Indra's monthly report appears to count energy on the day it was delivered, so a session that runs past midnight at the end of a month lands in a different month there. The totals can differ by tens of kWh: February 2026 was 411.49 kWh in one live report against 357.6 kWh for the sessions that started in February. Neither figure is wrong; they count different things.

## Diagnostics

To report a problem, open **Settings** → **Devices & Services** → **Indra EV Charger**, choose the three-dot menu and **Download diagnostics**. The file holds the latest poll for each charger plus its firmware version, connection method, installation state and tariff. Your email, login token, mobile key, MAC addresses, serial numbers, address, postcode, coordinates, installer notes, account ids, names and vehicle registrations are replaced with `**REDACTED**` before the file is written, so it is safe to attach to an issue.

## Known Limitations

### Limits of history, statistics and commands
- **Charging history** comes from Indra's session reports. A session is counted whole on the day it started; there is no per-day split.
- **Long-term statistics** are filled only when you run `indra.import_statistics`; nothing imports them automatically.
- **Pause, resume and interrupt** follow Indra's published API description. They have not been tried against a live charger, so Indra's limits on `limit` (beyond the charger's 32 A) are unknown.
- **Charge profiles and tariffs** have no controls or entities. Diagnostics shows the charger's tariff.

### Known Issues
- Magic link authentication requires manual email click (this is how Indra's auth works)

## Compatibility

- **Charger:** Indra Smart PRO 7.4kW (Type 2)
- **Home Assistant:** 2026.8+ (the release the tests run against)
- **Python:** 3.13+ (as Home Assistant 2026.8 requires)

Also reported to work with older Kaluza/ChargedEV branded chargers that have been migrated to Indra's platform.

## Running the tests

```bash
python -m pip install -r requirements_test.txt
python -m pytest
```

The tests use [pytest-homeassistant-custom-component](https://github.com/MatthewFlamm/pytest-homeassistant-custom-component) and need Linux or macOS. The Indra API is mocked, so they don't need a charger or an account.

## Credits

- Built for the Home Assistant community

## License

MIT License - see [LICENSE](LICENSE)

## Disclaimer

This is an unofficial integration and is not affiliated with or endorsed by Indra Renewable Technologies Ltd. Use at your own risk.

---

**Keywords:** Indra Smart PRO, Indra EV charger, Kaluza charger, ChargedEV, Home Assistant EV integration, smart home charging, solar EV charging, 7kW home charger, Type 2 charger, British EV charger
