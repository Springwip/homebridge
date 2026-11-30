<p align="center"><img src="custom_components/adaptive_homekit/brand/icon@2x.png" alt="" width="128"></p>

# Adaptive HomeKit Bridge for Home Assistant

A Home Assistant custom integration (installable through HACS) that exposes your Home Assistant
lights to **Apple Home** as real HomeKit accessories, with full support for **Adaptive Lighting**.
The built-in HomeKit Bridge integration of Home Assistant does not implement it.

It works with any `light` entity that supports brightness and colour temperature, whatever the
manufacturer: Philips Hue (White Ambiance, White and Color Ambiance, light strips), Govee,
Zigbee2MQTT, ZHA, deCONZ, etc.

* 100 % local: HAP (HomeKit Accessory Protocol) on your network, no Hue or Govee cloud.
* Runs inside Home Assistant, with the libraries of its built-in HomeKit integration
  (HAP-python): no Node.js, no add-on.
* Driven by Home Assistant events (push), no polling.
* **Adaptive Brightness**: brightness that follows the real position of the sun (seasons,
  twilight, night hours), with profiles per room (Home Assistant areas, optional window
  orientation), per function (main, ambient, reading…) and per light; hourly curves as an
  option and as a fallback. Independent from Adaptive Lighting, and coordinated with it.
* **Device Intelligence**: lights are identified from Home Assistant's registries (manufacturer,
  model, model ID, firmware, integration). Their documented characteristics (lumens, watts,
  colour temperature range, LED type…) come from a local, sourced model library of 172 models;
  other lights are described by what Home Assistant reports and can be completed by hand. The
  brightness can then be calibrated on the real light output.
* Scales to large installations: measured with 200 lights on two bridges (see
  [docs/PERFORMANCE.md](docs/PERFORMANCE.md)).
* User interface available in English and French.

> **What has and has not been verified**: see [Verification status](#verification-status).

---

## Requirements

| | |
|---|---|
| Home Assistant | **2026.10 or newer** (tested on **2026.10.4** and **2026.11.3**) |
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

### Upgrading from a 0.x version

Update through HACS and restart: the configuration is migrated automatically and nothing is lost
(lights, settings, entity ids, history, automations, HomeKit pairing and accessories). The
details are in the [changelog](CHANGELOG.md#upgrading-from-a-0x-version).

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

Services: `adaptive_homekit.disable_adaptive_lighting` and `adaptive_homekit.resume_adaptive_brightness`
/ `adaptive_homekit.suspend_adaptive_brightness` (`light` entities), and
`adaptive_homekit.reset_pairing` (bridge).

## Adaptive Brightness

Adaptive Lighting (Apple) manages the **colour temperature**. Adaptive Brightness (this
integration) manages the **brightness**, following the **real position of the sun** at your home,
the room, the function of each light and its hardware. Each can be enabled without the other.

It is **disabled after installing or upgrading**, so your lights never change brightness by
surprise. To enable it, turn on the bridge's **Adaptive Brightness** switch or go to **Configure →
Adaptive Brightness → Global profile**.

### Modes

* **Brightness on turn on**: when a light goes from off to on, it gets the brightness computed
  for the current sun position and its profile. If it is turned on from HomeKit, this happens in
  the same command.
* **Continuous adjustment**: while a light is on, its brightness follows the sun with long
  native transitions (5 minutes by default). A command is sent only when the difference
  reaches the threshold (2 % by default).

The two modes can be used together or separately, and both use the same engine. Adaptive
Brightness never turns a light off: the target is always at least 1 %.

### The sun

Sun data comes from Home Assistant, using the location configured in Home Assistant (no second
location setting, nothing downloaded):

* **Sun integration first** (`sun.sun`: elevation, azimuth, rising), otherwise
* **computed locally** from Home Assistant's coordinates (the same `astral` library the Sun
  integration uses);
* **hourly curve as fallback** when sun data is unavailable (for example with the source set to
  *Sun integration only* and the integration removed). The trace says so.

The **elevation** of the sun is the central input. The level changes **progressively**, never at
fixed sunrise / sunset events:

| Sun | Effect |
|---|---|
| high (≥ 30° by default) | artificial light reduced to the **daytime level** (40 %) |
| going down | brightness rises progressively |
| sunset, civil twilight (down to −6°) | reaches the **evening level** (80 %) |
| night hours (22:30 → 06:30 by default) | moves to the **night level** (10 %), gradually over 60 minutes |

Seasons come from the sun itself: the winter noon sun stays low (about 18° in Paris), so winter
days keep more artificial light than summer days, and short winter afternoons reach the evening
level early. Night hours use the wall clock, so DST changes simply follow the clock; polar day
and night work too, since only the elevation is used.

The daylight estimate is **only an estimate** from the sun's position: it does not know about
clouds, curtains or neighbouring buildings, and it is never presented as a lux value. A light
sensor can measure it instead (below).

### Light sensors (lux, optional)

A light sensor (any Home Assistant `sensor` with the *illuminance* device class, in lx) can
**measure** the daylight instead of estimating it from the sun: clouds, storms and shade are then
taken into account. Set it in **Global profile** (a sensor for the whole house) or in a **room**
(its own sensor, which replaces the house's for that room).

| Setting | Values | Default |
|---|---|---|
| Light sensor (lux) | an illuminance sensor, or empty | none: the sun estimate |
| Light sensor placement | *Outdoors* / *In the room* (room form: *Automatic*) | outdoors for the house's sensor, in the room for a room's own sensor |
| Full daylight at | lux read as full daylight | 10 000 lx outdoors, 300 lx in a room |

* The level is read on a logarithmic scale, from 10 lx (no daylight) to the *full daylight*
  level, and replaces the sun's part of the computation: the day, evening and night levels,
  night hours, functions and limits work exactly as before. The trace says
  *light sensor 6 lx (outdoors) → daylight 0.00 …* instead of *sun 52.3° → …*.
* **Outdoors**: the measurement is the daylight itself; the room's windows, orientation and
  exposure still apply, as with the sun.
* **In the room**: the sensor also sees the lights. To avoid a loop (more light measured →
  lower brightness → less light measured…), it is only read while **every exposed light using it
  is off**, 60 s after the last one went off. While they are on, the last reading **follows the
  sun** from when it was taken (a room measured at half the sun's potential stays at half as the
  sun sets) for up to 4 hours, then the sun estimate is used. Windows and orientation are not
  applied: the sensor already measures the room.
* **Checked against the sun**: once the sun is below civil twilight (−6°), nothing counts as
  daylight, whatever a sensor reads (porch light, a neighbour's lamp). An outdoor sensor reading
  10 lx or less with the sun more than 10° high is taken as covered or faulty: the sun estimate
  is used and the trace says so.
* **Fallback**: when the sensor is unavailable, missing or not in lx, the sun estimate is used
  and the trace says why. Without a sensor, nothing changes.
* The day chart shows the sun estimate: a sensor only knows the present.

### Rooms: orientation and exposure (optional)

For each room (Home Assistant area) you can set:

* whether it has **windows** (without, daylight is ignored),
* the **orientation** of the windows (N, NE, E, …): combined with the sun's **azimuth**, a room
  facing the sun gets the full daylight effect, a room on the other side gets the diffuse share
  (60 %),
* its **exposure** (shaded, normal, very sunny), its **sensitivity to daylight** (0–100 %),
* its own levels (evening, day, night), night hours, limits and hourly curve.

### Functions

Each light can have a **function**, independent of the room and of the manufacturer. A function
**modulates the room's levels without replacing them**:

| Function | Factor | Limits | Solar sensitivity | At night |
|---|---|---|---|---|
| Main lighting | ×1.0 | 1–100 % | 100 % | dims with the room |
| Ambient lighting | ×0.7 | 1–70 % | 80 % | dims with the room |
| Decorative lighting | ×0.4 | 1–35 % | 30 % | dims with the room |
| Indirect lighting | ×0.8 | 1–80 % | 80 % | dims with the room |
| Functional lighting | ×1.0 | 40–100 % | 50 % | dims, but not below 40 % |
| Reading light | ×1.0 | 60–100 % | 30 % | keeps the evening level |
| Circulation lighting | ×0.8 | 1–80 % | 100 % | dims with the room (quick turn on) |
| Work lighting | ×1.0 | 60–100 % | 40 % | keeps the evening level |

These are starting points, not measurements: every value can be changed in **Functions**.

**Suggestions.** Configure → Adaptive Brightness → **Individual lights** suggests a function for
each light that has none, from its name ("Plafonnier", "Lampe de lecture", "Néon"…), its form
in the model library (strip, neon, pendant, floor lamp…) or, failing that, its room. The reason is
shown next to each suggestion; nothing is applied until you accept it, and a function you chose
yourself is never changed.
A function's minimum is a floor that wins over the room's maximum, so a reading lamp stays
readable in a dim bedroom. Its maximum is a cap, so a decorative light stays discreet. The
room's levels, night hours and daylight remain the room's.

### Profiles: global → room → function → light

| Level | Where | What it sets |
|---|---|---|
| Global | Configure → Adaptive Brightness → Global profile | solar or curve mode, sun source, light sensor, evening / day / night levels, night hours, daylight sensitivity, modes, transitions, engine settings |
| Room | … → Rooms | ambience (levels, night hours, limits), windows, orientation, exposure, light sensor, mode, its own hourly curve |
| Function | … → Functions | factor, limits (floor / cap), solar sensitivity, night behaviour, transitions |
| Light | … → Individual lights | function, room, factor, any of the above for that light only, calibration factor |

* **Rooms** are Home Assistant **areas**: the area of the light, otherwise the area of its device.
  You can assign a different room manually per light.
* Each level stores **only what it changes**; editing a parent never overwrites a child.
  **Restore inheritance** deletes the settings of a room, function or light.
* The room form shows a **suggested night minimum** for the kind of room, recognised from its
  name (bedroom 5 %, living room 25 %, …). It is never applied automatically.

How the target is computed, in this order, applying each step once:

1. **base level**: `evening + (day − evening) × daylight`, where `daylight` = room estimate (sun
   elevation, orientation, sensitivity) × the function's solar sensitivity; blended towards the
   night level over the night hours. In curve mode, or without sun data: the hourly curve;
2. × the brightness factor (light, otherwise function);
3. limited to the combined limits (room ∩ function, the function's floor winning);
4. optional lumen calibration (see Device Intelligence);
5. limited to what the device accepts: its documented minimum, 1–100 %.

### Transparency

* **Configure → Adaptive Brightness**: the overview, rooms and lights show the sun now (elevation,
  phase, source, dawn / sunrise / sunset / dusk), a **chart of the target over today** with the
  sun's elevation, and for each light the computation step by step, e.g. *sun 17.7° → daylight
  0.73 × response 0.80 → awake level 57 % · night 0 % → base 57 % × factor 0.7 → limits 1–70 % →
  40 %* (an ambient lamp in Paris at 13:00 on 21 December).
* The **Target brightness** sensor of each light exposes the same trace as attributes
  (`computation`: sun elevation and azimuth, daylight estimate, night weight, base, factor,
  limits, final; `profiles`: what the global, room, function and light levels contribute;
  `sources`: where every setting comes from). Room sensors expose the room's source, sun
  elevation and daylight.

### Hourly curve (fallback / curve mode)

A level in **curve** mode uses a 24 h curve instead of the sun. The global curve is also the
fallback when sun data is unavailable. Enter one `HH:MM brightness` per line; values are
interpolated linearly in Home Assistant's local time, including across midnight. **Preview**
shows the chart before saving.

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

The library ships with the integration (`device_library.json`, **172 models**):

| Manufacturer | Models |
|---|---|
| Philips Hue / Signify | 41 (bulbs, GU10, candles, filament, lightstrips, Gradient Signe, Bloom, Iris, Go, Play, Ensis, Centris, Infuse, Aurelle and Surimu panels, outdoor Lily, Calla, Impress, Resonate, Appear, Nyro, Amarant, Dymera, Festavia, Flux, LivingColors Aura) |
| IKEA | 23 (TRÅDFRI E27/E14/GU10, KAJPLATS Matter-over-Thread, FLOALT panels, PILSKOTT pendant) |
| Aqara | 21 (T2 bulbs E27/E26/GU10/E14, LED Strip T1 and T2, Downlight T2, Ceiling Light T1M / T1, Nebula H1, Spotlight T2 / V1) |
| Govee | 13 (E26 and GU10 bulbs, BR30, floor lamps, Glide Hexa, RGBIC strips, neon ropes) |
| Müller-Licht (tint) | 13 (E27, E14, GU10, strips, panel, Amela, Cano, Dalia, Nolia, Stella) |
| TP-Link Tapo | 13 (L510E, L530E, L535E, L550E, L531E, L430C, L630, L730 downlights, L900, L920, L930 strips) |
| Nanoleaf | 14 (Essentials, Shapes, Lines, Elements, Canvas, Blocks, Skylight, 4D) |
| Paulmann | 12 (Zigbee E27, E14, GU10, filament ST64 / G95 / G125) |
| LIFX | 9 (A19, A21, BR30, candles, GU10, Beam, lightstrip) |
| WiZ | 4 · Shelly: 4 · Ledvance / OSRAM: 3 · Yeelight: 2 |

**172 models from 13 manufacturers.** The full list, with references, Home Assistant identifiers
and values, is in [docs/CATALOG.md](docs/CATALOG.md) (generated from the library).

- **Every value carries the URL and a verbatim quote of its source.** Manufacturer pages, data
  sheets and the EU EPREL database (registered by the manufacturer) count as official;
  retailers and community databases such as zigbee2mqtt.io are labelled as such.
- **Missing values stay empty.** Nothing is estimated or copied from another model. For example,
  the FLOALT 60×60 has no lumen value, because it is not documented and the 30×30 figure is not
  reused. The KAJPLATS GU10 reports "575lm" in its name but is officially rated 470 lm; names
  are never used as specifications.
- **Shared identifiers give a choice, never a wrong model.** Some products report a generic
  identifier (Zigbee strings like "RGBWW", one model id for two sizes of a kit…). When both
  products are in the library the light is shown as *ambiguous* and you choose; when the identifier
  is also used by products that are not in the library, it is not used at all, and the light stays
  *not identified* rather than receiving another product's values.
- **Computed values say so.** When a manufacturer gives a value per metre (strips), the total
  for the documented length is computed and labelled *computed*, never presented as published.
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

### Functions and hardware

See [Adaptive Brightness → Functions](#functions): main, ambient, decorative, indirect,
functional, reading, circulation and work lighting. A light's own factor replaces the function
factor; it never multiplies it.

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
* **Device Intelligence**: only the models in the library are recognised automatically. Some
  integrations report identifiers that do not name a commercial product (WiZ module names,
  Yeelight `color4`, LIFX product names shared by several bulbs): the model must then be chosen
  by hand. The library contains no product images (none could be sourced reliably).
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
  * An indoor light sensor cannot tell daylight from lamps the bridge does not control (lights
    not exposed, other sources): keep it away from them, or use an outdoor sensor.
  * Light sensor readings are used at each evaluation (every 5 minutes by default), not on every
    change of the sensor, so that passing clouds do not make the lights pump.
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

Verified automatically (see `tests/`; 375 tests, run in continuous integration with ruff, mypy,
Hassfest and HACS validation):

| Check | Result |
|---|---|
| Byte-for-byte parity with **HAP-NodeJS 0.14.3** (write responses, read responses, supported configuration, temperatures over 22 h × 6 brightness levels) | ✅ identical |
| HomeKit bridge and Adaptive Lighting: protocol, TLV8, capabilities, transitions, brightness, manual changes from every source, restarts, expired schedule, missing or unavailable light, failing service, throttled notifications, capability changes, HomeKit port in use, mDNS advertisement | ✅ |
| Adaptive Brightness: solar engine (summer and winter, short and long days, twilight, night hours, DST, polar night, room orientation and exposure, the eight functions), hourly curves, profiles and inheritance, rooms from areas and devices, suspension and resume, both modes, coexistence with Adaptive Lighting, no command loops | ✅ |
| Device Intelligence: identification (exact / probable / ambiguous / unknown), whole-word manufacturer matching, light groups, library integrity (unique keys and identifiers, sources, no community photometry, generated catalogue up to date), decisions, download | ✅ |
| Configuration: every form serialised exactly like the Home Assistant frontend does (probatio), options layout, migration chain 1.1 → 1.4, damaged storage repaired | ✅ |
| **Large installations** (50, 100, 150, 200 lights): every light served at every cycle within 8 s, no repeated command, one command at a time on slow lights, the user's command never overridden, no memory growth, no timer left after unload; see [docs/PERFORMANCE.md](docs/PERFORMANCE.md) | ✅ |
| **Real end-to-end test** (`tests/e2e/run_e2e.sh`): a real Home Assistant 2026.11.3 with real `LightEntity` objects simulating Hue/Govee, paired by a **real HomeKit controller** (`aiohomekit`, the library behind Home Assistant's HomeKit Controller integration) over TCP using the QR setup code; correct accessory database; Adaptive Lighting enabled exactly like Apple Home does (write with response); temperature commands sent to the lights; state restored after a Home Assistant restart; deactivation by a manual write; Adaptive Brightness applied at turn on; setup code never in the logs; no blocking I/O | ✅ |
| **Real large installation** (`tests/e2e/run_scale.sh`): 200 lights on two bridges on a real Home Assistant 2026.11.3 | ✅ |

**Verified on real Apple hardware**: the bridge added to Apple Home on an iPhone with a
home hub, the **Adaptive Lighting** option shown in the settings of the lights, and the lights
following it through the day, together with Adaptive Brightness and Device Intelligence.

To check it on your installation:

1. add the bridge in Apple Home;
2. open the settings of a colour-temperature light: the **Adaptive Lighting** option must be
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
# large installation on a real Home Assistant (200 lights, two bridges):
tests/e2e/run_scale.sh .venv/bin/python
pytest tests/test_scale.py -s            # 50 / 100 / 150 / 200 lights, simulated time
```

Layout:

```
custom_components/adaptive_homekit/
  __init__.py           setup, unload, migrations, services, QR code and chart views
  const.py              constants and option keys
  adaptive_lighting.py  Adaptive Lighting protocol (independent of Home Assistant)
  brightness_curve.py   24 h brightness curve, interpolation (independent of Home Assistant)
  brightness_profiles.py  global → room → function → light resolution, solar target computation
  adaptive_brightness.py  per light Adaptive Brightness controller (modes, suspension)
  interventions.py      commands sent and manual-change classification (shared by both engines)
  status.py             global and room aggregates (sensors, overview, diagnostics)
  options.py            layout of the options (one section per light) and migration
  brightness_flow*.py   Adaptive Brightness screens (base, global, rooms, lights)
  curve_svg.py          curve / day chart with the sun's elevation (SVG)
  solar.py              sun position, events, daylight estimate (independent of Home Assistant)
  sun_provider.py       sun data from Home Assistant (Sun integration / location)
  lux_provider.py       light sensors (lux): validation, indoor readings with the lights off
  hardware.py           hardware values with source and confidence, merge rules
  catalog.py            model library and identification (exact / probable / ambiguous)
  device_library.py     identification from HA registries, local store, optional download
  device_library.json   sourced model library (172 models)
  device_flow.py        Device Intelligence screens
  function_hints.py     suggested function of a light (name, form, room)
  brightness_labels.py  runtime texts of the Adaptive Brightness screens (English, French)
  tlv.py                TLV8 with list support
  accessory.py          Lightbulb accessory ⇄ light entity, single command channel, AL loop
  bridge.py             HAP server, pairing, Home Assistant events, caches
  helpers.py            Home Assistant helpers (service targets, child devices, names)
  capabilities.py       capability detection
  storage.py            stable aid/iid, schedules, cache (repaired if damaged)
  config_flow.py        configuration UI
  entity.py             entity levels and devices (bridge / room / light)
  sensor.py binary_sensor.py switch.py button.py diagnostics.py
  translations/         en.json, fr.json
tests/                  pytest + HAP-NodeJS parity + scale + end to end (tests/e2e)
scripts/catalog_doc.py  generates docs/CATALOG.md from the model library
docs/                   ARCHITECTURE.md, PERFORMANCE.md, CATALOG.md, icon.svg
```

## License

Adaptive HomeKit Bridge is free software, released under the
[GNU General Public License version 3](LICENSE) or, at your option, any later version
(`GPL-3.0-or-later`). You may use, study, modify and
redistribute it; modified versions you distribute must remain under the same license, with their
source code.

The Adaptive Lighting protocol module (`adaptive_lighting.py`) is a Python port of
[HAP-NodeJS](https://github.com/homebridge/HAP-NodeJS), licensed under the
[Apache License 2.0](LICENSES/Apache-2.0.txt), which is compatible with the GPL version 3. See
[NOTICE](NOTICE) for the details and the licenses of the runtime dependencies.
