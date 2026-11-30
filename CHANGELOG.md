# Changelog

Versions are numbered `x.y`:

- `0.y` (0.1, 0.2, …): minor versions, before the first validated release;
- `1.y` (1.0, 1.1, …): major versions, starting with 1.0, the first release confirmed to show
  Adaptive Lighting in the Apple Home app on real Apple hardware.

## 0.6

- **Device Intelligence**: lights are identified from Home Assistant's registries, whatever the
  integration (Hue, ZHA, Zigbee2MQTT, Matter, deCONZ, Govee, WiZ, LIFX, Tapo…). The result is
  exact, probable, ambiguous (candidates proposed, never chosen arbitrarily) or unknown.
- Local model library (67 models: Philips Hue, IKEA TRÅDFRI / KAJPLATS / FLOALT, Govee, WiZ,
  Nanoleaf, LIFX, Yeelight, TP-Link Tapo, Ledvance / OSRAM), each value with its source URL,
  quote and confidence level; missing values are never estimated.
- Reported and documented values are merged (user > reported > documentation) and conflicts are
  shown with both sources.
- Screens to review lights, choose a model, validate, correct, mark a value as unknown, and
  search again. Optional privacy-safe download of the latest library (a static file; nothing is
  sent).
- Optional lumen calibration (a share of a reference flux converted with documented lumens;
  approximation clearly labelled), with a per-light calibration factor.
- Functional profiles (ceiling, ambient, reading, LED strip, indirect): light > function > room >
  global.
- Hardware information in the target-brightness sensors and in the diagnostics (no serial
  numbers).

## 0.5

- Rooms (completing the room-profile specification):
  - The configuration lists show the level used by each light as **Global / Room / Individual**
    (French: Global / Pièce / Individuel), in the language configured in Home Assistant.
  - The room list shows each room's profile, its effective min/max limits, its lights, and the
    chart of every room that has its own curve.
  - The room form suggests the indicative night minimum for the kind of room, recognised from its
    name: bedroom 5 %, living room 25 %, entrance 35 %, hallway 25 %, dining room 40 %, kitchen
    35 %, bathroom 20 %, office 30 %. The suggestion is never applied automatically.
- New test: editing the global profile and curve from the UI keeps room and light
  customisations.

## 0.4

- **Adaptive Brightness**: brightness following a 24 h curve (linear interpolation, midnight,
  local time and daylight saving time), with two independent modes: brightness on turn on and
  continuous adjustment with native transitions.
- Profiles global → room (Home Assistant areas, from the entity or its device, or assigned
  manually) → light, with per-field inheritance, a brightness factor per light, and
  minimum/maximum limits.
- Manual changes (HomeKit, Home Assistant users, optionally automations, manufacturer apps)
  suspend the automatic control of that light (2 h by default). It resumes at expiry, at the
  next turn on, or through the `resume_adaptive_brightness` service.
- Coordination with Adaptive Lighting: one command per adjustment (brightness + colour
  temperature), fades are not interrupted, and the two features stay independent.
- Configuration screens with curve charts and preview, a master switch, target-brightness
  sensors, and `resume_` / `suspend_adaptive_brightness` services.
- Adaptive Brightness settings apply live, without restarting HomeKit.
- Configuration migration 1.1 → 1.2: Adaptive Brightness is added disabled, and existing
  settings are kept.

## 0.3

- Fix lights that could not be turned off from Apple Home: iOS writes `On` as `0` / `1`
  (not `false` / `true`), and `0` was handled as a turn-on request.
- Tests and the end-to-end controller now send booleans exactly like iOS.

## 0.2

- Fix "Invalid handler specified" when adding the integration on recent Home Assistant
  releases: `async_extract_referenced_entity_ids` moved from `helpers.service` to
  `helpers.target`.
- Fix a crash at bridge start-up when the optional `base36` package (needed by HAP-python for
  the pairing QR code) is not installed: it is now a requirement, and a missing QR code is no
  longer fatal.
- The setup code and URI are logged at debug level while the bridge is unpaired.
- Tested on Home Assistant 2026.2.3, 2026.10.4 and 2026.11.3.

## 0.1

- First release: HomeKit bridge for Home Assistant lights with Apple Adaptive Lighting
  (protocol verified byte-for-byte against HAP-NodeJS).
- Automatic capability detection (Hue, Govee, any `light` with colour temperature),
  optional RGB emulation, per light limits and offset.
- Manual change detection (HomeKit, Home Assistant services, manufacturer apps).
- Persistent pairing, accessory ids and Adaptive Lighting schedules.
- Configuration UI, status entities, diagnostics, French and English translations.
