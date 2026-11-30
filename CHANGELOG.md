# Changelog

Versions are numbered `vX.y.z`. 1.0.0 is the first release validated on real Apple hardware; it
consolidates everything developed in the 0.x series. The detailed history of the 0.x versions
remains in Git (commits and the `v0.10.0` and `v0.11.0` tags).

## [Unreleased]

### Added

- **Light sensors (lux) in Adaptive Brightness.** A light sensor, for the whole house (Global
  profile) or for a room, measures the daylight instead of estimating it from the sun's
  position, so that clouds, storms and shade are taken into account.
  - **Outdoor** sensors replace the sun's part of the computation; the room's windows,
    orientation and exposure still apply.
  - **Indoor** sensors (default for a room's own sensor) also see the lights, so they are read
    only while every exposed light using them is off (60 s after the last one went off), so there
    is no feedback loop.
  - Logarithmic scale from 10 lx (no daylight) to the *full daylight* level (10 000 lx outdoors,
    300 lx in a room by default, adjustable).
  - Unavailable sensor, missing sensor or a value not in lx: the sun estimate is used and the
    computation says why. Without a sensor nothing changes; no migration.
  - **Fused with the sun's position**: a kept indoor reading follows the sun since it was taken
    (same share of the sun's potential; by difference near night) for up to 4 hours instead of
    staying frozen; nothing counts as daylight after civil dusk (porch lights, neighbours'
    lamps); an outdoor sensor reading darkness (≤ 10 lx) with the sun above 10° is taken as
    covered or faulty and the sun estimate is used. No new setting.
  - The computation trace, the target sensors (`computation.daylight`: lux, placement, held) and
    the room sensors (`daylight_source`, `lux`) show the measurement.

## [1.0.0] - first stable release

Adaptive HomeKit Bridge exposes Home Assistant lights to Apple Home as native HomeKit
accessories, with Apple **Adaptive Lighting** (colour temperature), **Adaptive Brightness**
(brightness following the sun, the room and the use of each light) and **Device Intelligence**
(identification of the hardware and its documented characteristics).

Validated on real Apple hardware: the bridge added to Apple Home on an iPhone with a home hub, the
Adaptive Lighting option shown in the lights' settings and followed through the day, together with
Adaptive Brightness and Device Intelligence.

### Features

**HomeKit bridge**

- A HomeKit bridge inside Home Assistant (HAP-python, the library of Home Assistant's built-in
  HomeKit integration): no Node.js, no add-on, no cloud; HAP over the local network, advertised
  with Home Assistant's own mDNS (zeroconf).
- Any `light` entity becomes a HomeKit *Lightbulb* with the characteristics it supports: on/off,
  brightness, colour temperature, hue and saturation.
- Several bridges can run side by side, up to 149 lights each (HomeKit's limit), each on its own
  port (default 21080, outside the range of the built-in bridge).
- Pairing from a notification with the **QR code** and the setup code; the setup code is never
  written to the logs or the console. A service and a button reset the pairing.
- Stable accessory ids (aid) and characteristic ids (iid), persisted: renaming an entity, adding a
  light or restarting never makes Apple Home see new devices, so rooms, names, scenes and
  automations in Apple Home are kept.
- Push only: driven by Home Assistant events, no polling.
- Optional advertised IP address (Docker, several networks); lights also exposed by the built-in
  HomeKit bridge are flagged.

**Apple Adaptive Lighting**

- The *Adaptive Lighting* option appears in Apple Home for every light with brightness and colour
  temperature, exactly like for a native bulb (a home hub is required: an Apple rule).
- Protocol implemented from HAP-NodeJS (Homebridge) and verified **byte for byte** against it:
  transition curves (TLV8 with lists), write responses, supported configuration, temperatures over
  a full day for six brightness levels.
- The temperature follows Apple's curve and the light's brightness (brighter is cooler), at the
  update interval requested by the home hub; HomeKit notifications are throttled to the
  requested threshold.
- Applied as soon as a light turns on, in the same command when it is turned on from HomeKit; no
  command while a light is off or when the change is below a threshold.
- **Automatic deactivation on a manual colour change**, like a native bulb: from Apple Home or
  Siri; from Home Assistant (UI, automations, scripts, scenes, voice assistants: any
  `light.turn_on` carrying a colour, whatever its target: entity, device, area, floor, label,
  group); from the manufacturer's app or a remote when the integration reports it (optional).
  A brightness-only change keeps Adaptive Lighting and recomputes the temperature.
- Schedules persisted and restored after a restart.
- Per light: Adaptive Lighting on or off, warmest / coolest temperature, temperature offset, and
  **RGB emulation** for lights without a white channel (the temperature is converted to
  hue / saturation).
- Service `adaptive_homekit.disable_adaptive_lighting`.

**Adaptive Brightness**

- Brightness that follows the **real position of the sun** at home: the elevation drives a
  progressive daylight estimate from civil twilight (−6°) to full daylight (30°, configurable).
  A high sun gives the day level, a setting sun raises the brightness, dusk reaches the evening
  level, and night hours (wall clock) bring the night level gradually. Seasons, short and long
  days, twilight, daylight saving time and polar day / night follow from the computation.
- Sun data from Home Assistant: the Sun integration first, otherwise computed locally from
  Home Assistant's location (with the same `astral` library); nothing downloaded, no second
  location setting. Hourly curves (24 h, linear interpolation, across midnight) as an alternative
  mode and as the automatic fallback.
- Two independent modes: **brightness on turn on** (in the same command when turned on from
  HomeKit) and **continuous adjustment** with long native transitions, only when the difference
  reaches a threshold; lights without native transitions move by limited steps.
- **It never fights you**: a manual brightness change suspends the automatic control of that
  light (2 h by default); it resumes at expiry, at the next turn on (option) or with
  `adaptive_homekit.resume_adaptive_brightness`; `adaptive_homekit.suspend_adaptive_brightness`
  suspends on demand. Changes are classified by origin: the integration's own commands are
  ignored; Apple Home, Siri, HomeKit scenes and Home Assistant users suspend; automations and
  scripts suspend or not (option); changes reported with no service call (wall dimmer,
  manufacturer app) suspend (option). A brightness given together with a turn on is respected.
- Works together with Adaptive Lighting: one command per adjustment (the brightness and the
  colour temperature Apple's curve gives for it, with the same transition); a running fade is
  never interrupted (temperature updates resend the brightness target with the time left); colour
  changes do not suspend Adaptive Brightness and brightness changes do not turn Adaptive Lighting
  off.
- Disabled after installation, so that no light changes brightness by surprise; its settings
  apply live, without restarting the HomeKit server.

**Entities, services and diagnostics**

- Entities on four levels of Home Assistant devices: **global** (bridge: status, counters,
  master switches, pairing), **room** (one device per area with exposed lights: adaptive state
  `active` / `partial` / `suspended` / `inactive`, target brightness), **individual** (on the
  light's own device, which is not modified: Adaptive Lighting, Adaptive Brightness switch,
  target brightness, manual suspension) and **diagnostic** (model, synchronisation with the last
  command and error; disabled by default).
- Names follow Home Assistant's convention (device + entity); brightness entities are not
  created for on/off lights.
- The target-brightness sensors expose the whole computation (`computation`, `profiles`,
  `sources`, hardware).
- Services: `disable_adaptive_lighting`, `resume_adaptive_brightness`,
  `suspend_adaptive_brightness`, `reset_pairing`.
- Diagnostics download without keys, setup code, serial numbers or coordinates.

**Configuration screens** (English and French, following Home Assistant's language)

- Setup: bridge name, port, lights. Options: status and compatibility of every light, choice of
  lights, per-light HomeKit settings, bridge settings.
- Adaptive Brightness: an overview with the sun now (elevation, phase, source, dawn / sunrise /
  sunset / dusk) and a **chart of the target over today** with the sun's elevation; global
  profile, rooms, functions and individual lights, each with the computation step by step;
  hourly curves edited as text with a chart preview.
- Device Intelligence: every light with what Home Assistant reports and its documented
  characteristics, each value with its source and confidence.

### Hardware intelligence (Device Intelligence)

- Lights are identified from Home Assistant's registries (manufacturer, model, model id,
  firmware, integration), whatever the integration: Hue, ZHA, Zigbee2MQTT, Matter, deCONZ,
  Govee, WiZ, LIFX, Tapo… The entity or device name chosen by the user is never used.
- The result is **exact**, **probable**, **ambiguous** (several candidates: you choose, nothing
  is picked arbitrarily) or **unknown** (the reported values are still shown and can be
  completed). Manufacturer names are matched on whole words (LUMI → Aqara, MLI → Müller-Licht,
  Allterco → Shelly); a reference of another manufacturer is never accepted.
- **Light groups** are identified from their members: identical bulbs take their model
  ("4 × …", lumens per bulb); different or unidentified members are reported as such.
- **Model library of 172 models from 13 manufacturers**, bundled: Philips Hue / Signify (41),
  IKEA (23), Aqara (21), Nanoleaf (14), Govee (13), Müller-Licht tint (13), TP-Link Tapo (13),
  Paulmann (12), LIFX (9), WiZ (4), Shelly (4), Ledvance / OSRAM (3), Yeelight (2). Full list in
  `docs/CATALOG.md`, generated from the library and checked by the tests.
- **Every value is sourced**: URL and verbatim quote, with a confidence level derived from the
  source (official: manufacturer pages, data sheets, EPREL; retailer; community; computed).
  Missing values stay empty: nothing is estimated or copied between variants; values computed
  from a per-metre figure are labelled as computed.
- Identifiers shared by several products give an *ambiguous* result when all of them are in the
  library; an identifier also used by products outside the library is not used, so the light
  stays unknown rather than receiving another product's values.
- Reported and documented values are merged (user > reported > documented) and conflicts are
  shown with both sources. You can choose the model, validate, correct a value, mark it unknown
  or search again; these decisions are stored apart from the brightness preferences.
- Capability detection from the light's attributes (colour modes, Kelvin range, transitions,
  effects); Adaptive Lighting is never offered to a light that cannot render it.
- Optional, privacy-safe **download of the latest library** from this repository: one request
  for a static file, nothing sent, only when a light is not identified (at most weekly) or on
  demand; the result, or the reason of a failure, is shown.

### Personalisation

- Profiles **global → room → function → light**, each level storing only what it changes;
  editing a parent never overwrites a child, and *Restore inheritance* removes a level's
  settings. Every value shows where it comes from.
- **Rooms** are Home Assistant areas (from the light or its device, or assigned manually), with
  their own evening / day / night levels and night hours, limits, windows, **orientation**
  (combined with the sun's azimuth), exposure, daylight sensitivity, mode and hourly curve; a
  suggested night minimum for the kind of room, never applied automatically.
- **Eight functions**: main, ambient, decorative, indirect, functional, reading, circulation and
  work, each with a factor, a floor and a cap, a solar sensitivity, a night behaviour and
  transitions, all editable. A function modulates the room's needs without replacing them: its
  floor wins over the room's maximum, its maximum is a cap.
- **Suggested functions** for lights without one, from their name, their form in the model
  library or their room, with the reason; applied only when accepted.
- Per light: function, room, brightness factor, limits, any profile setting, Adaptive Brightness
  on or off (also as a switch entity).
- Optional **lumen calibration**: the target is read as a share of a reference flux and
  converted from each light's documented lumens (an approximation, labelled as such), with a
  per-light calibration factor.
- Engine settings: sun source, full-daylight elevation, evaluation interval, threshold, maximum
  step, transitions, suspension length and handling of automations.

### Performance and reliability

- **Large installations**, measured at 50, 100, 150 and 200 lights (two bridges above 149), in
  simulated time and on a real Home Assistant 2026.11.3: every light served at every cycle,
  within 8 s, with no repeated command and at most one command running per light; a cycle with
  nothing to change sends nothing (details in `docs/PERFORMANCE.md`).
- Adaptive Brightness queue: the lights away from their target are queued once and served in
  order, in small batches every 0.25 s (at most 20 commands a second per bridge); a new cycle
  never cancels the queue; the target is computed when the command is sent.
- One automatic command at a time per light: on a slow light the next update is deferred and
  recomputed; commands from Apple Home are never held back and keep the last word.
- Caches for profiles, rooms, hardware identification and sun conditions, invalidated on option
  and registry changes; each cycle refreshes only the entities that depend on the time, a light's
  entities are refreshed once per change, and global and room entities once, coalesced.
- No blocking I/O in the event loop (checked on a real instance); HomeKit configuration changes
  are written in the background, once per burst.
- Restarts: pairing, accessory ids, Adaptive Lighting schedules and suspensions are restored;
  restored lights are started progressively. A light missing at startup keeps its accessory,
  built from cached capabilities, and is updated when it appears; a light whose capabilities
  change is rebuilt with the same ids.
- Failures: an unavailable light receives no command and is caught up when it returns; a failing
  light warns once, then reports its recovery; a damaged storage file is repaired, keeping every
  valid id; if the HomeKit port is in use, nothing is left behind and Home Assistant retries.
- One mechanism shared by both engines records what was sent and classifies every change, so
  the bridge never mistakes its own commands (including the intermediate values of a fade) for
  manual changes.

### Corrections

Important fixes made during development and included in 1.0.0:

- Lights could not be turned off from Apple Home (iOS writes `On` as `0` / `1`).
- "Invalid handler specified" when adding the integration on recent Home Assistant versions; a
  missing `base36` package no longer stops the bridge.
- With a short interval, lights at the end of a long list were never adjusted by Adaptive
  Brightness (each cycle cancelled the commands not yet sent).
- Automatic commands piled up on slow lights, and a slow automatic command could complete after
  a command from Apple Home and override it.
- A blocking file write in the event loop when a light's capabilities changed.
- A HomeKit port already in use left listeners behind, and the bridge stayed stopped until the
  next restart.
- The model library download failed silently (a single network read; the failure was only
  logged at info level).
- Errors resolving service targets were hidden; Adaptive Brightness did quadratic work per
  cycle.

### Compatibility

- **Home Assistant 2026.10 or newer** (Python 3.14). Forms and service schemas use `probatio`,
  Home Assistant's validation library.
- Tested on Home Assistant **2026.10.4** (unit and integration tests) and **2026.11.3** (real
  end-to-end test with a real HomeKit controller, `aiohomekit`, and the large-installation
  benchmark).
- Apple: iOS / iPadOS 14 or newer; a home hub (HomePod, HomePod mini or Apple TV) for Adaptive
  Lighting.
- Dependencies: `HAP-python` ≥ 5.0.0, `PyQRCode`, `base36` (the libraries of the built-in HomeKit
  integration).
- Quality: ruff, mypy, Hassfest and HACS validation in continuous integration; tests covering the
  protocol (HAP-NodeJS parity), the engines, the configuration screens (every form serialised as
  the Home Assistant frontend does), migrations, robustness and scale.
- License: GPL-3.0-or-later; the Adaptive Lighting module derived from HAP-NodeJS keeps its
  Apache-2.0 attribution (`NOTICE`).

### Upgrading from a 0.x version

Nothing to do: configurations are migrated automatically and nothing is lost.

- Configuration 1.1 → 1.4: Adaptive Brightness is added, disabled; the global hourly curve
  becomes the fallback of the solar mode, while rooms, functions and lights with their own curve
  keep it; the functions *ceiling* and *LED strip* become *main* and *decorative*; all the
  settings of a light are stored in one section.
- Entities keep their unique ids, hence their entity ids, history, statistics and automations.
  Since 0.7, per-light entities live on the light's own device.
- Pairing, accessory ids and schedules are kept: Apple Home sees the same accessories.
