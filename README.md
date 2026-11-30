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
* **Adaptive Brightness**: brightness that follows a 24 h curve, with profiles per room (Home
  Assistant areas) and per light. Independent from Adaptive Lighting, and coordinated with it.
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
| `switch.<bridge>_adaptive_brightness` | Adaptive Brightness master switch (applied without restarting HomeKit) |
| `sensor.<bridge>_lights_under_adaptive_brightness` | lights under automatic control; attributes: compatible, suspended |
| `sensor.<bridge>_<light>_target_brightness` | target brightness now; attributes: profile level, room, setting sources, curve value, factor, limits, current brightness, suspension |

Services: `adaptive_homekit.disable_adaptive_lighting` and `adaptive_homekit.resume_adaptive_brightness`
/ `adaptive_homekit.suspend_adaptive_brightness` (`light` entities), and
`adaptive_homekit.reset_pairing` (bridge).

## Adaptive Brightness

Adaptive Lighting (Apple) manages the **colour temperature**. Adaptive Brightness (this
integration) manages the **brightness** according to the time of day. Each can be enabled
without the other.

It is **disabled after installing or upgrading**, so your lights never change brightness by
surprise. To enable it, turn on `switch.<bridge>_adaptive_brightness` or go to **Configure →
Adaptive Brightness → Global profile**.

### Modes

* **Brightness on turn on**: when a light goes from off to on, it gets the brightness of the
  curve for the current time. If it is turned on from HomeKit, this happens in the same command.
* **Continuous adjustment**: while a light is on, its brightness follows the curve with long
  native transitions (5 minutes by default). A command is sent only when the difference
  reaches the threshold (2 % by default).

The two modes can be used together or separately. Adaptive Brightness never turns a light
off: the target is always at least 1 %.

### Curve

The default curve is 00:00 5 %, 02:00 5 %, 05:00 10 %, 06:00 30 %, 08:00 75 %, 12:00 100 %,
15:00 90 %, 17:00 70 %, 20:00 40 %, 22:00 20 % and 23:00 10 %.

* Between points, values are interpolated linearly, including between the last point of the day
  and the first point of the next day.
* Times use the local time zone of Home Assistant (wall-clock time). When the clocks go back,
  the repeated hour gives the same values twice; when they go forward, the skipped hour is never
  used.
* To edit a curve, enter one `HH:MM brightness` per line. You can tick **Preview** to see the
  chart before saving. The chart is shown in the configuration form, with an orange marker at
  the current time.

### Profiles: global → room → light

| Level | Where | What it can set |
|---|---|---|
| Global | Configure → Adaptive Brightness → Global profile / Global curve | everything, plus the engine settings (interval, threshold, maximum step per evaluation, automation handling) |
| Room | … → Rooms | its own curve, minimum and maximum, modes, transitions, suspension duration |
| Light | … → Individual lights | the same as a room, plus a **brightness factor**, a manual room assignment, or disabling Adaptive Brightness for that light |

* The room form shows a **suggested night minimum** for the kind of room, recognised from its
  name: bedroom 5 %, living room 25 %, entrance 35 %, hallway 25 %, dining room 40 %, kitchen
  35 %, bathroom 20 %, office 30 %. It is a preference that you enter yourself if you want it;
  it is never applied automatically.
* **Rooms** are Home Assistant **areas**: the area of the light, otherwise the area of its device.
  You can assign a different room manually per light. A light with no room uses the global
  profile.
* Each level stores **only what it changes**. Editing a parent therefore never overwrites a
  child's customisations. **Restore inheritance** deletes the settings of a room or a light.
* The overview, the room list and the light list show which level each light uses: **Global**,
  **Room** or **Individual** (French: Global, Pièce, Individuel). The room list also shows each
  room's limits and its curve. The `sensor.<bridge>_<light>_target_brightness` sensors expose the
  same information as attributes (`global` / `room` / `light`), plus the source of every setting.

How the target is computed, in this order, applying each step once:

1. value of the effective curve at the current local time;
2. × the light's factor (e.g. 0.5 for an LED strip, 1.25 for a reading lamp);
3. limited to the effective profile's minimum and maximum;
4. limited to what the device accepts (1–100 %).

A factor above 1.0 makes a light brighter than its room, but never above the effective
maximum. For example, with a living-room curve at 40 % and a room maximum of 45 %, a reading lamp
with factor 1.25 gets 45 %, not 50 %. If it should go higher, give that lamp its own maximum.

### Manual changes

Adaptive Brightness does not fight you. After a manual brightness change, it **suspends the
automatic control of that light** for 2 hours (configurable). It resumes when the suspension
expires, or at the next turn on (option). The `adaptive_homekit.resume_adaptive_brightness`
service resumes it immediately.

| Origin of the brightness change | Treated as |
|---|---|
| A command sent by this integration | its own: ignored |
| Apple Home slider, Siri, HomeKit scene or automation | manual: suspends |
| `light.turn_on` with brightness from a user (dashboard, app, voice assistant) | manual: suspends |
| `light.turn_on` with brightness from an automation, script, scene or another integration | option: suspend (default) or keep control |
| Change reported by the light with no service call (Hue/Govee app, wall dimmer) | manual: suspends (can be turned off) |

A brightness given together with a turn on (`turn_on` with `brightness_pct`) is respected.

### Working with Adaptive Lighting

The two engines never send conflicting commands. A brightness adjustment carries, in the same
command and with the same transition, the colour temperature Apple's curve gives for the new
brightness. While a brightness fade is running, colour-temperature updates resend the brightness
target with the time left instead of interrupting the fade. Colour changes do not suspend
Adaptive Brightness, and brightness changes do not turn Adaptive Lighting off.

The colour temperature depends on brightness in Apple's protocol itself (brighter means cooler).
That link comes from Adaptive Lighting, not from this integration.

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
  few seconds. Adaptive Brightness settings are the exception: they apply without a restart.
* **Adaptive Brightness**:
  * Curves are edited as text points, with a chart preview. Dragging points on the chart is not
    possible in Home Assistant's built-in configuration forms.
  * HomeKit does not say *who* wrote a brightness. Apple Home sliders, Siri, HomeKit scenes and
    HomeKit automations are therefore all treated as manual changes.
  * Home Assistant tells users and automations apart by `context.user_id`. A script started from
    the UI counts as a user.
  * Changes made outside Home Assistant are detected only if the light's integration reports them.
    Changes reported more than 15 s after the end of one of our fades, and within 3 % of what we
    asked for, are treated as ours.
  * When a light is turned on from Home Assistant or a wall switch, it can show its previous
    brightness for about half a second before the curve value is applied. When it is turned on
    from HomeKit, the value is sent in the same command.
  * The evaluation interval, threshold and step are global (not per room or light).
  * It only manages the lights exposed by the bridge.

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
| 95 tests (protocol, TLV8, capabilities, Home Assistant integration: transitions, brightness, manual changes from every source, restarts, expired schedule, missing or unavailable light, failing service, throttled notifications, 60 lights, configuration UI) | ✅ |
| **Real end-to-end test** (`tests/e2e/run_e2e.sh`): a real Home Assistant 2026.2.3 and 2026.11.3 with real `LightEntity` objects simulating Hue/Govee, paired by a **real HomeKit controller** (`aiohomekit`, the library behind Home Assistant's HomeKit Controller integration) over TCP using the QR setup code; correct accessory database; Adaptive Lighting enabled exactly like Apple Home does (write with response); temperature commands sent to the lights; state restored after a Home Assistant restart; deactivation by a manual write; no blocking I/O | ✅ |
| mDNS `_hap._tcp` advertisement (bridge category, paired status) | ✅ |
| Adaptive Brightness: 76 tests (curve, midnight, daylight saving time, profiles, rooms from areas and devices, manual association, factors, limits, both modes, suspension, expiry, resume at turn on, restart, unavailable light, 40 lights, coexistence with Adaptive Lighting, no command loops, migration, configuration UI); end to end on HA 2026.11.3 (turn on from HomeKit applies the curve) | ✅ |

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
  brightness_curve.py   24 h brightness curve, interpolation (independent of Home Assistant)
  brightness_profiles.py  global → room → light resolution, target computation
  adaptive_brightness.py  per light Adaptive Brightness controller (modes, suspension)
  brightness_flow.py    Adaptive Brightness configuration screens
  curve_svg.py          curve chart (SVG)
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
