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
- **Temperature** - Charger temperature (°C)
- **Current Session Energy** - Energy added since the car was plugged in (kWh)
- **Last Session Energy** - Energy from the last completed charging session (kWh)
- **Total Energy** - Lifetime energy delivered (kWh)
- **Grid Power (CT Clamp)** - Total grid import power (kW)
- **Charging Schedule** - Active schedule name with start/end times, days, and target as attributes
- **Energy this month**: kWh charged in sessions that started this calendar month (Home Assistant's time zone). Resets on the 1st, so it works as a monthly total in statistics. Attributes: `session_count`, `energy_kwh_by_charge_owner`.
- **Energy last month**: the same total for the previous calendar month.

### Binary Sensors
- **Charging** - Whether the charger is actively charging
- **Cable Connected** - Whether a cable is plugged in

### Diagnostic Sensors
- **Connected** - Charger online status
- **Supply Issue** / **Charge Interrupted** / **Device Fault** / **Low Current Warning** - Fault indicators
- **Boost Active** / **Locked** / **Grid Frequency** - Additional status info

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

If the token can't be refreshed (for example, Home Assistant was offline for longer than the 30 days a token lasts), Home Assistant shows a **Reconfigure** prompt for the integration under **Settings** → **Devices & Services**. Follow it to get a new magic link for the same email; your entities and history are kept.

### Options
After setup, you can configure:
- **Update interval** - How often to poll for updates (30-300 seconds, default 60)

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

Monthly totals and this action read Indra's session history. Finished sessions are stored locally and not downloaded again. The monthly sensors update every 30 minutes.

### `indra.import_statistics`

Imports your finished charging sessions into Home Assistant's long-term statistics, so charging history shows in the Energy dashboard and in statistics graphs. Each charger gets one statistic, `indra:charging_energy_<charger id>` (named "Indra charging energy", in kWh). To show it in the Energy dashboard, add it as an individual device under **Settings** → **Dashboards** → **Energy**.

| Field | Required | Description |
|---|---|---|
| `start_date` | no | First day to import. By default the import covers the last 36 calendar months, this one included, but never before 1 January 2024. |
| `config_entry_id` | only with more than one Indra account | Which Indra account to use. |

```yaml
action: indra.import_statistics
data:
  start_date: "2026-01-01"
```

Each session's energy is counted in the hour it started. If Indra has power readings for the session, the energy is split across the hours in proportion to the power drawn in each. It is never spread evenly over the time the car was plugged in, because a session can stay open for weeks.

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
