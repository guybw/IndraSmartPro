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

## Known Limitations

### Not Yet Implemented
- **Charge Profiles** - Switch between different charging profiles
- **Tariff Integration** - The API has tariff-related endpoints
- **Historical Data** - Transaction history and historical telemetry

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
