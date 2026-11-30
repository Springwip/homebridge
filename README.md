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
* **Device Intelligence**: only the models in the library are recognised automatically (67 at
  release); others are described by what Home Assistant reports and can be completed by hand.
  Some integrations report identifiers that do not name a commercial product (WiZ module names,
  Yeelight `color4`, LIFX product names shared by several bulbs): the model must then be chosen
  manually. The library contains no product images (none could be sourced reliably), so the
  image area is usually empty.
* **Adaptive Brightness**: brightness that follows a 24 h curve, with profiles per room (Home
  Assistant areas) and per light. Independent from Adaptive Lighting, and coordinated with it.
* **Device Intelligence**: lights are identified from Home Assistant's registries (manufacturer,
  model, model ID, firmware, integration). Their documented characteristics (lumens, watts,
  colour temperature range, LED type…) come from a local, sourced model library. The brightness
  can then be calibrated on the real light output.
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

### Entities

Entities are grouped on Home Assistant devices, at four levels. Names follow Home Assistant's
convention, *device name + entity name* (for example **Sofa bulb Target brightness**); the light
name is never repeated in the entity name.

**Global — the bridge device**

| Entity (name) | Purpose |
|---|---|
| Status | `running`, `waiting_for_pairing`, `stopped`, `disabled`; lists exposed and missing lights |
| Adaptive Lighting - active lights | lights currently in adaptive mode; attributes: compatible lights |
| Adaptive Brightness - active lights | lights under automatic brightness control; attributes: compatible, suspended |
| Adaptive Brightness - suspended lights | lights suspended after a manual change, and which ones |
| Adaptive Brightness (switch) | master switch, applied without restarting HomeKit |
| HomeKit bridge (switch, *configuration*) | enable or disable the bridge |
| Paired with Apple Home (*diagnostic*) | paired or not (setup code as an attribute while unpaired) |
| Connected Apple devices (*diagnostic, disabled by default*) | open HomeKit connections |
| Reset HomeKit pairing (button, *configuration, disabled by default*) | reset the pairing |

**Room — one device per Home Assistant area with exposed lights**, placed in that area and
linked to the bridge:

| Entity (name) | Purpose |
|---|---|
| Adaptive lighting | `active` (every compatible light adaptive), `partial`, `suspended`, `inactive`; attributes: lights, counts, profile used (room / global) |
| Target brightness | target of the room's profile now (before per-light factors); attributes: min / max limits |

Room entity ids are `sensor.<area>_adaptive_lighting` and `sensor.<area>_target_brightness`.

**Individual — on the light's own device** (the device created by Hue, ZHA, Zigbee2MQTT, Govee…,
which is not modified). A light without a device gets a small device of its own, in its area.

| Entity (name) | Purpose |
|---|---|
| Adaptive Lighting | Adaptive Lighting active; attributes: compatibility, reason when unsupported, K range, current target temperature, schedule, reason of the last deactivation |
| Adaptive Brightness (switch) | enable or disable Adaptive Brightness for this light only; turning it back to the inherited value removes the individual setting |
| Target brightness | target now; attributes: profile level, room, function, setting sources, curve value, factor, limits, current brightness, suspension, hardware |
| Manual suspension | `on` while suspended after a manual change; attributes: until, reason, source |

Entities that only make sense with brightness (switch, manual suspension) are not created for
on/off lights.

**Diagnostic — on the light's device, disabled by default** (enable them from the entity
settings when needed):

| Entity (name) | Purpose |
|---|---|
| Model | identified model; attributes: manufacturer, references, identification result, lumens and their confidence, power, validated |
| Synchronisation | `in_sync`, `adjusting`, `suspended`, `off`, `not_controlled`, `unavailable`, `error`; attributes: last command sent and when, last error and when |

**Upgrading from 0.6 or earlier:** existing entities keep their entity ids, history, statistics
and automations (their unique ids are unchanged); only their device and friendly name change.
New installs get entity ids derived from the new names (Home Assistant 2026.10 and later also
prefix them with the area). See the [changelog](CHANGELOG.md#07) for the full old/new mapping.

Services: `adaptive_homekit.disable_adaptive_lighting` and `adaptive_homekit.resume_adaptive_brightness`
/ `adaptive_homekit.suspend_adaptive_brightness` (`light` entities), and
`adaptive_homekit.reset_pairing` (bridge).

## Adaptive Brightness

Adaptive Lighting (Apple) manages the **colour temperature**. Adaptive Brightness (this
integration) manages the **brightness** according to the time of day. Each can be enabled
without the other.

It is **disabled after installing or upgrading**, so your lights never change brightness by
surprise. To enable it, turn on the bridge's **Adaptive Brightness** switch or go to **Configure →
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
  room's limits and its curve. The lights' **Target brightness** sensors expose the
  same information as attributes (`global` / `room` / `light`), plus the source of every setting.

How the target is computed, in this order, applying each step once:

1. value of the effective curve at the current local time;
2. × the brightness factor (light, otherwise function; e.g. 0.5 for an LED strip, 1.25 for a
   reading lamp);
3. limited to the effective profile's minimum and maximum (preferences);
4. optional lumen calibration (see Device Intelligence);
5. limited to what the device accepts: its documented minimum, 1–100 %.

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

## Device Intelligence (hardware characteristics)

**Configure → Device Intelligence** shows, for every light:
- what Home Assistant reports: manufacturer, model, model ID, hardware and firmware versions,
  integration, technology, colour modes, colour temperature range, transitions and effects;
- the model identified in the **local library** and its documented characteristics: luminous
  flux, power, efficacy, LED type, kind, base, length for strips, minimum brightness;
- for **every value**, its source (a link to the manufacturer page or data sheet) and its
  confidence level.

### Identification

Identification works the same way whatever the integration (Hue, ZHA, Zigbee2MQTT, Matter,
deCONZ, Govee, WiZ, LIFX, Tapo…). It uses the manufacturer, model and model ID from the device
registry, never the entity or device name you chose. Each exact reference is a separate model:
two TRÅDFRI bulbs of the same range never share characteristics unless each is documented.

| Status | Meaning |
|---|---|
| ✅ identified | an exact identifier matched a single model |
| 🟡 probable | a reference was found inside the model string, or the manufacturer was not confirmed |
| ❓ ambiguous | several models match (e.g. a Hue integration that only reports "Hue color lamp"): **you choose**, nothing is picked arbitrarily |
| ⚠️ not identified | not in the library: the values reported by Home Assistant are still shown, and you can enter the documented characteristics yourself |

You can choose or change the model, validate the characteristics, correct a value, mark a value
as **unknown**, or start a new search.

### The model library

The library ships with the integration (`device_library.json`, **67 models**):

| Manufacturer | Models |
|---|---|
| Philips Hue / Signify | 17 (E26/E27 bulbs including 2024 generations, GU10, E14 candles, filament, Lightstrip Plus, Gradient, Go, Play) |
| IKEA | 22 (TRÅDFRI E27/E14/GU10, KAJPLATS Matter-over-Thread, FLOALT panels) |
| Govee | 10 (bulbs, BR30, floor lamp, Glide Hexa, RGBIC strips, neon rope) |
| WiZ | 4 · Nanoleaf: 3 · LIFX: 3 · Yeelight: 2 · TP-Link Tapo: 3 · Ledvance / OSRAM: 3 |

- **Every value carries the URL and a verbatim quote of its source.** Manufacturer pages, data
  sheets and the EU EPREL database (registered by the manufacturer) count as official;
  retailers and community databases such as zigbee2mqtt.io are labelled as such.
- **Missing values stay empty.** Nothing is estimated or copied from another model. For example,
  the FLOALT 60×60 has no lumen value, because it is not documented and the 30×30 figure is not
  reused. The KAJPLATS GU10 reports "575lm" in its name but is officially rated 470 lm; names
  are never used as specifications.
- When Home Assistant and the documentation disagree (e.g. on the colour temperature range),
  the value Home Assistant reports is used for control, and the conflict is shown with both
  sources.

**Privacy:** identification is always local. If you allow it (Device Intelligence → Model
library), the integration can download the latest version of the library from this repository.
That download is a single request for a static file: no model, identifier, serial number or
configuration is sent. It happens only when a light is not identified (at most once a week) or
when you ask for it. Offline, the bundled library is used. Hardware decisions are stored
separately from your brightness preferences: changing a room or a profile never changes them.

> **Why not search the web from Home Assistant?** Manufacturers publish no API for their data
> sheets. Reading their web pages automatically would be fragile (pages generated by JavaScript,
> frequent redesigns) and could attach a value to the wrong product. The research is therefore
> done when the library is built, with sources and quotes, and the library is updated through the
> repository.

### Lumen calibration (optional)

The same percentage does not produce the same light on every bulb: 50 % of a 1600 lm bulb is
about the light of a 800 lm bulb at 100 %. With **lumen calibration** (global, room, function or
light level), the curve is read as a share of a **reference flux** (800 lm by default) and
converted for each light from its documented lumens.

For example, with a reference of 806 lm and a curve at 50 %:
- an 806 lm TRÅDFRI is set to 50 %;
- a 1055 lm TRÅDFRI is set to 38 %;
- both give about 403 lm.

- It is an **approximation**, always labelled as such. Light output is assumed proportional to
  the brightness level (linear dimming), because real dimming curves are not published. Rated
  lumens are measured in white (usually 2700 K or 4000 K).
- It is not applied in colour modes, or without lumen data. A light that cannot reach the
  requested flux is set to 100 % and flagged.
- For strips and panels, the documented flux is for the documented length or number of panels.
  Correct it in Device Intelligence if yours differs.
- An individual **calibration factor** adjusts a light whose perceived output differs from its
  rating.
- The estimated flux is shown as "≈ … lm (estimate)", never as a measurement.

### Functions

Configure → Adaptive Brightness → **Functions**: profiles for ceiling lights, ambient lamps,
reading lamps, LED strips and indirect lighting (brightness factor, limits, transitions…). The
order of precedence is **light > function > room > global**. A light's own factor replaces the
function factor; it never multiplies it.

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
3. turn it on: the light's **Adaptive Lighting** binary sensor becomes `on` and the light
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
  hardware.py           hardware values with source and confidence, merge rules
  catalog.py            model library and identification (exact / probable / ambiguous)
  device_library.py     identification from HA registries, local store, optional download
  device_library.json   sourced model library (67 models)
  device_flow.py        Device Intelligence screens
  tlv.py                TLV8 with list support
  accessory.py          Lightbulb accessory ⇄ light entity, adaptive loop, manual change detection
  bridge.py             HAP server, pairing, Home Assistant events
  capabilities.py       capability detection
  storage.py            stable aid/iid, schedules, cache
  config_flow.py        configuration UI
  entity.py             entity levels and devices (bridge / room / light)
  sensor.py binary_sensor.py switch.py button.py diagnostics.py
  translations/         en.json, fr.json
tests/                  pytest + HAP-NodeJS parity + end to end
```
