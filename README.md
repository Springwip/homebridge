# Adaptive HomeKit Bridge for Home Assistant

A Home Assistant custom integration (installable through HACS) that exposes your Home Assistant
lights to **Apple Home** as real HomeKit accessories, with full support for **Adaptive Lighting**.
The built-in HomeKit Bridge integration of Home Assistant does not implement it.

It works with any `light` entity that supports brightness and colour temperature, whatever the
manufacturer: Philips Hue (White Ambiance, White and Color Ambiance, light strips), Govee,
Zigbee2MQTT, ZHA, deCONZ, etc.

* 100 % local: HAP (HomeKit Accessory Protocol) on your network, no Hue or Govee cloud.
* No additional dependency: uses HAP-python, already used by the built-in HomeKit integration.
* Driven by Home Assistant events (push), no polling.
* User interface available in English and French.

> **What has and has not been verified**: see [Verification status](#verification-status).

---

## Requirements

| | |
|---|---|
| Home Assistant | 2026.2 or newer (tested on **2026.2.3**, **2026.10.4** and **2026.11.3**) |
| Apple | iOS / iPadOS 14 or newer |
| **Home hub** | **HomePod, HomePod mini or Apple TV**, required for Adaptive Lighting (an Apple requirement that also applies to native bulbs) |
| Network | Home Assistant and the Apple devices on the same local network, mDNS (Bonjour) allowed |

## Installation

### With HACS (recommended)

1. HACS → ⋮ menu → **Custom repositories** → add `https://github.com/Springwip/homebridge`,
   category **Integration**.
2. Search for **Adaptive HomeKit Bridge** → **Download**.
3. Restart Home Assistant.

### Manually

Copy `custom_components/adaptive_homekit` into the `config/custom_components/` folder of Home
Assistant, then restart.

## Configuration

1. **Settings → Devices & services → Add integration → Adaptive HomeKit Bridge**.
2. Choose a bridge name and a TCP port (default `21080`, outside the range of the built-in bridge,
   which starts at `21063`).
3. Select the lights to expose (at most 149 per bridge; you can create several bridges).
4. A notification shows the **QR code** and the **setup code**. In Apple Home:
   **+ → Add Accessory** → scan the code.
5. In Apple Home, open the settings of a light: the **Adaptive Lighting** option is shown for
   compatible lights. Turn it on.

### Options (Settings → Devices & services → Adaptive HomeKit Bridge → Configure)

* **Status and compatibility**: bridge state, pairing, setup code, and for every light its
  capabilities and Adaptive Lighting compatibility. Lights also exposed by the built-in HomeKit
  Bridge are flagged.
* **Select lights**.
* **Settings of one light**:
  * enable or disable Adaptive Lighting for this light;
  * **RGB emulation** for lights without a white channel (e.g. Govee RGB): the colour temperature
    is converted to hue/saturation;
  * **warmest / coolest** colour temperature allowed (e.g. limit a light to 2700–5000 K);
  * **offset** applied to the adaptive temperature (in mired, positive = warmer).
* **Bridge settings**: enable or disable the bridge, transition used for adaptive updates (for
  lights that support transitions), minimum change before a command is sent, detection of changes
  made outside HomeKit, advertised IP address (Docker, multiple networks).

### Entities (on the bridge device)

| Entity | Purpose |
|---|---|
| `sensor.<bridge>_status` | `running`, `waiting_for_pairing`, `stopped`, `disabled`; lists exposed and missing lights |
| `binary_sensor.<bridge>_paired_with_apple_home` | paired or not (setup code as an attribute while unpaired) |
| `sensor.<bridge>_connected_apple_devices` | open HomeKit connections |
| `sensor.<bridge>_lights_with_adaptive_lighting` | number of lights currently in adaptive mode |
| `binary_sensor.<bridge>_<light>_adaptive_lighting` | Adaptive Lighting active; attributes: compatibility, reason when unsupported, K range, current target temperature, schedule start/end, reason of the last deactivation |
| `switch.<bridge>_bridge` | enable or disable the bridge |
| `button.<bridge>_reset_homekit_pairing` | reset the pairing (disabled by default) |

Services: `adaptive_homekit.disable_adaptive_lighting` (`light` entities) and
`adaptive_homekit.reset_pairing` (bridge).

## Hardware compatibility

| Light | Home Assistant capabilities | Adaptive Lighting |
|---|---|---|
| Hue White Ambiance | brightness + `color_temp` | ✅ native |
| Hue White and Color Ambiance, Hue light strips | `color_temp` + `xy` | ✅ native (hue/saturation kept in sync) |
| Govee with tunable white | `color_temp` + `rgb` | ✅ native (device range, e.g. 2000–9000 K) |
| Govee RGB / RGBIC without white | `rgb` / `hs` | ⚙️ only with **RGB emulation** enabled (approximate rendering) |
| Dimmer only | `brightness` | ❌ (no colour temperature) |
| Plug / on-off | `onoff` | ❌ |

Detection is automatic (`supported_color_modes`, `min/max_color_temp_kelvin` range, transition
support). The option is **never** offered to Apple Home for a light that lacks the capabilities.

## How it works

* Apple Home sends a 24 h curve, renewed every day by the home hub. Every ~60 s the bridge computes
  the temperature for the current time and brightness and applies it with `light.turn_on`
  (`color_temp_kelvin`). Brightness is taken into account like on a native bulb: the brighter the
  light, the cooler it gets.
* No command is sent while a light is off or when the value barely changes. The temperature is
  applied as soon as the light turns on, in the same command when it is turned on from HomeKit.
* **Automatic deactivation** when the colour or temperature is changed manually:
  * from Apple Home or Siri;
  * from Home Assistant (UI, automation, script, scene, voice assistant): any `light.turn_on`
    carrying a colour, whatever the target (entity, area, device…);
  * from the Hue or Govee app or a remote, when the light's integration reports the change
    (can be turned off).

  A **brightness-only** change does not turn Adaptive Lighting off: the temperature is recomputed.
  Updates sent by the bridge itself are never mistaken for manual changes.
* State is kept across Home Assistant restarts (schedule, accessory ids, pairing).

Technical details: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Running alongside the built-in HomeKit Bridge

Both integrations can run at the same time (different ports and mDNS names). However, **do not
expose the same light in both**, or it will appear twice in Apple Home. Exclude those lights from
the filter of the built-in bridge. The "Status and compatibility" screen flags likely duplicates.

## Known limitations

* **Home hub required**: without a HomePod or Apple TV, Apple Home does not show the option. This
  is an Apple rule, not a limitation of the bridge.
* **Unpublished protocol**: Apple does not document this part of HAP. The implementation
  reproduces exactly the one in HAP-NodeJS (Homebridge), obtained by reverse engineering. A future
  iOS version could change it; Homebridge carries the same risk.
* **Turning on outside HomeKit**: when a light is turned on from Home Assistant or the
  manufacturer's app, it can show its previous temperature for about 1 s before being corrected.
  When turned on from HomeKit, the right temperature is sent in the same command.
* **Changes made outside Home Assistant** (Hue/Govee app): only detected if the light's
  integration reports the state. With some cloud-based Govee integrations, updates can be slow or
  missing.
* **RGB emulation**: white is approximated with coloured LEDs; the result depends on the device.
* Updating the bridge (adding or removing lights, changing options) restarts the HAP server for a
  few seconds.

## Troubleshooting

* **The Adaptive Lighting option does not appear**: check the home hub (Home → Home Settings →
  Home Hubs); check that the `compatibility` attribute of the `…_adaptive_lighting` sensor is
  `native` or `emulated`; close and reopen Apple Home.
* **The bridge cannot be found**: mDNS blocked (VLAN, firewall) or Docker without
  `network_mode: host`; set the "advertised IP address" option.
* **Diagnostics**: Settings → Devices & services → Adaptive HomeKit Bridge → ⋮ →
  *Download diagnostics* (no keys, no setup code). Detailed logs:

  ```yaml
  logger:
    logs:
      custom_components.adaptive_homekit: debug
  ```

## Verification status

Verified automatically (see `tests/`):

| Check | Result |
|---|---|
| Byte-for-byte parity with **HAP-NodeJS 0.14.3** (write responses, read responses, supported configuration, temperatures over 22 h × 6 brightness levels) | ✅ identical |
| 93 tests (protocol, TLV8, capabilities, Home Assistant integration: transitions, brightness, manual changes from every source, restarts, expired schedule, missing or unavailable light, failing service, throttled notifications, 60 lights, configuration UI) | ✅ |
| **Real end-to-end test** (`tests/e2e/run_e2e.sh`): a real Home Assistant 2026.2.3 and 2026.11.3 with real `LightEntity` objects simulating Hue/Govee, paired by a **real HomeKit controller** (`aiohomekit`, the library behind Home Assistant's HomeKit Controller integration) over TCP using the QR setup code; correct accessory database; Adaptive Lighting enabled exactly like Apple Home does (write with response); temperature commands sent to the lights; state restored after a Home Assistant restart; deactivation by a manual write; no blocking I/O | ✅ |
| mDNS `_hap._tcp` advertisement (bridge category, paired status) | ✅ |

**Not verified**: the option being displayed in the Apple Home app on a real iPhone with a home
hub. That test requires Apple hardware, which was not available in the development environment.
The bridge exposes the same characteristics and produces the same responses as HAP-NodeJS, which is
known to make the option appear on Homebridge accessories, but the final check has to be done on
your installation:

1. add the bridge in Apple Home;
2. open the settings of a Hue White Ambiance light: the **Adaptive Lighting** option must be
   there;
3. turn it on: `binary_sensor.<bridge>_<light>_adaptive_lighting` becomes `on` and the light
   changes temperature through the day.

Please open an issue with the diagnostics if it does not.

## Development

```bash
python3.14 -m venv .venv && . .venv/bin/activate
pip install -r requirements_test.txt
pytest                                    # unit and integration tests
(cd tests/hap_nodejs_harness && npm install) && pytest tests/test_hap_nodejs_parity.py
# end to end (real Home Assistant + real HomeKit controller):
python3.14 -m venv /tmp/ctrl && /tmp/ctrl/bin/pip install aiohomekit
tests/e2e/run_e2e.sh .venv/bin/python /tmp/ctrl/bin/python
```

Layout:

```
custom_components/adaptive_homekit/
  adaptive_lighting.py  Adaptive Lighting protocol (independent of Home Assistant)
  tlv.py                TLV8 with list support
  accessory.py          Lightbulb accessory ⇄ light entity, adaptive loop, manual change detection
  bridge.py             HAP server, pairing, Home Assistant events
  capabilities.py       capability detection
  storage.py            stable aid/iid, schedules, cache
  config_flow.py        configuration UI
  sensor.py binary_sensor.py switch.py button.py diagnostics.py
  translations/         en.json, fr.json
tests/                  pytest + HAP-NodeJS parity + end to end
```
