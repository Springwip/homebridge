# Changelog

Versions are numbered `vX.y.z`:

- `v0.y.z` (v0.1.0, v0.2.0, …): minor versions, before the first validated release;
- `v1.y.z` (v1.0.0, v1.1.0, …): major versions, starting with 1.0, the first release confirmed to show
  Adaptive Lighting in the Apple Home app on real Apple hardware.

## v1.0.0

First release validated on real Apple hardware: Adaptive Lighting shown and followed in the Apple
Home app (iPhone with a home hub), with Adaptive Brightness and Device Intelligence. Includes:

- **Large installations (final audit).** Measured on 50, 100, 150 and 200 lights (two bridges
  above 149, HomeKit's limit per bridge), in tests and on a real Home Assistant 2026.11.3; see
  `docs/PERFORMANCE.md`.
  - *Fixed: lights at the end of the list were never adjusted.* Each Adaptive Brightness cycle
    cancelled the commands the previous one had not sent yet (one every 0.25 s): with a short
    interval, only the first lights were ever served (40 per bridge with 10 s). Lights are now
    queued once, served in order, and a new cycle never cancels the queue. A queue is served
    within 8 s (small batches every 0.25 s, at most 20 commands a second per bridge), and only
    lights away from their target are queued (no timer per light).
  - *Fixed: commands piled up on slow lights.* A light that answers slowly (cloud, retries) no
    longer receives a new automatic command before the last one completed; the update is
    recomputed once it has. Commands from the Home app are never held back, and if a slow
    automatic command finishes after one of them, the user's command is sent again: the user
    always has the last word.
  - *Fixed: blocking file write in the event loop.* When a light's capabilities changed, the
    HomeKit configuration file was written in the event loop, once per light; it is now written
    in the background, once for a burst of changes.
  - *Fixed: HomeKit port already in use.* The listeners created before the failure stayed behind
    and the bridge did not start until the next restart; nothing is left behind now and Home
    Assistant retries the setup on its own.
  - Each cycle refreshes only the entities whose value depends on the time (targets, sun,
    synchronisation), and a light's entities are refreshed once per change: half the entity
    writes of a cycle where nothing moves.
- **Model library version 4: 172 models (100 added), 13 manufacturers.** New: Aqara (21),
  Müller-Licht tint (13), Paulmann (12), Shelly (4); more Philips Hue (23), Nanoleaf (11), LIFX (6)
  and TP-Link Tapo (10) models. Every value sourced with a quote; 9 requested references rejected
  for lack of reliable data. Full list in `docs/CATALOG.md` (generated).
- Manufacturer names reported as "LUMI" (Aqara) and "MLI" (tint) are recognised; names are
  matched on whole words so that a short alias cannot match another brand.
- Identifiers shared by several products are only used when all those products are in the
  library (then the light is shown as ambiguous); otherwise the light stays not identified rather
  than receiving another product's values.
- **Suggested functions**: the light list suggests a function for each light without one, from
  its name, its form in the model library (strip, neon, pendant, lamp…) or its room, with the
  reason. Nothing is applied until you accept it; a function you chose is never questioned.

## v0.11.0

- **Light groups** are identified from their members: a group of identical bulbs takes their
  model ("4 × …", lumens per bulb); a group of different or unidentified lights says so.
- Model library (version 3, 72 models): Govee H600D (GU10 bulb), H6072 (Lyra floor lamp), H61A2
  (neon rope 5 m), Philips LivingColors Aura (LLC014), IKEA PILSKOTT pendant; H619A strip lumens
  (130 lm/m × 5 m, marked as computed). Every value sourced, unpublished values left unknown.
- **Library download fixed and visible**: the file is read completely (in pieces) instead of a
  single network read; "Download now" stays on screen and shows the result, or the reason of a
  failure, which is also logged as a warning (it was logged at info level, hidden by default).

## v0.10.0

- **License: GNU GPL version 3 or later** (`GPL-3.0-or-later`, see `LICENSE`). The Adaptive Lighting module
  derived from HAP-NodeJS keeps its Apache-2.0 attribution (`NOTICE`, `LICENSES/Apache-2.0.txt`).
- **Project icon**, shown by Home Assistant from the integration itself (`brand/`, no
  submission to the brands repository needed); source in `docs/icon.svg`.
- **Requires Home Assistant 2026.10 or newer** (and Python 3.14, like Home Assistant itself).
  Check your version before updating; older versions are no longer supported.
- Forms and service schemas use **probatio**, the validation library Home Assistant has used
  since 2026.9, instead of voluptuous, which Home Assistant no longer uses itself.
- Compatibility code for older Home Assistant versions removed; `compat.py` is replaced by
  typed helpers in `helpers.py` (service targets, child devices).
- New test: every configuration form (18 screens) is serialised exactly as the Home Assistant
  frontend does.
- Tested on Home Assistant 2026.10.4 (unit tests) and 2026.11.3 (real end-to-end test with a
  HomeKit controller).

## v0.9.0

Technical audit and refactor: same features, same entities and identifiers, lighter at runtime.

- **Performance**: profiles, rooms, hardware identification and sun conditions are cached
  (invalidated on option or registry changes). A light's change refreshes its own entities, and
  the global and room entities are refreshed once, coalesced. For one cycle with 50 lights:
  34 200 → 50 profile resolutions, 350 → 100 entity writes, 1.8 s → 0.07 s CPU.
- **One mechanism for both engines** (`interventions.py`): what was sent to each light and the
  classification of every change (ours, or manual from HomeKit, a Home Assistant user, an
  automation or outside) are shared by Adaptive Lighting and Adaptive Brightness.
- **One section per light** in the options (configuration 1.4): the HomeKit / Adaptive Lighting
  settings and the Adaptive Brightness settings of a light are stored together. Automatic
  migration, nothing lost.
- **Robustness**:
  - a damaged storage file no longer stops the bridge (valid accessory ids are kept);
  - lights on Home Assistant 2026.10 child devices are identified through their parent;
  - service-target errors are no longer swallowed.
- **Logs**:
  - a failing light warns once, then reports its recovery;
  - the HomeKit setup code is never logged or printed to the console.
- **Quality**:
  - mypy clean on Home Assistant 2026.2 and 2026.10, added to CI with `ruff format`;
  - dead code removed;
  - long functions split;
  - Adaptive Brightness screens split into four modules.
- New tests (278): scaling, caches, classification of changes, concurrent AL + AB commands,
  failing lights, options layout and migration chain, damaged storage, child devices.

## v0.8.0

- **Solar Adaptive Brightness**: the engine follows the real position of the sun at home
  instead of fixed hours alone.
  - Sun data comes from Home Assistant's Sun integration first, otherwise it is computed locally
    from Home Assistant's location (no second location setting, nothing downloaded).
  - The **elevation** drives a progressive daylight estimate from civil twilight (−6°) to full
    daylight (30°). High sun gives the daytime level; a setting sun raises the brightness; dusk
    reaches the evening level; night hours bring the night level gradually.
  - This handles seasons, short winter and long summer days, twilight, DST and polar day/night.
  - Hourly curves remain available as a mode and as the automatic fallback when sun data is
    unavailable.
- **Rooms**: optional windows, orientation (with the sun's azimuth), exposure and daylight
  sensitivity, and their own evening / day / night levels and night hours.
- **Eight functional profiles**: main, ambient, decorative, indirect, functional, reading,
  circulation and work.
  - Each has built-in factor, limits, solar sensitivity, night behaviour and transitions, all
    editable.
  - Functions modulate the room's needs instead of overwriting them: the function's floor wins
    over the room's maximum, its maximum is a cap.
- Profile resolution and computation are centralised in one module. Factors and limits are
  applied once, and every step is kept.
- **Transparency**:
  - the sun now (elevation, phase, source, today's events);
  - a chart of the target over today with the sun's elevation;
  - the computation step by step for each light;
  - `computation` and `profiles` attributes on the target-brightness sensors;
  - room source, sun elevation and daylight on the room sensors.
- Lumen calibration reports the confidence of the lumen value used.
- Both modes (turn on, continuous) use the new engine. Manual changes and suspensions are
  unchanged. Apple Adaptive Lighting is unchanged.
- **Migration** (configuration 1.3):
  - `ceiling` → `main` and `led_strip` → `decorative`;
  - the global level becomes solar, and its curve is kept as the fallback;
  - rooms, functions and lights with their own curve keep it, in curve mode.

## v0.7.0

- **Entity organisation** in four levels on Home Assistant devices, without changing the
  Adaptive Lighting / Adaptive Brightness engines:
  - **global** (bridge device): status, counters, master switches;
  - **room**: one device per Home Assistant area with exposed lights, placed in that area, with
    its adaptive state (`active` / `partial` / `suspended` / `inactive`) and target brightness;
  - **individual**: each light's entities now live on the light's own device (Hue, ZHA, Govee…,
    not modified); a light without a device gets a small one of its own;
  - **diagnostic**: model and synchronisation (last command, last error), disabled by default.
- Friendly names follow Home Assistant's convention (*device + entity*), with no light name
  repeated: "Test bridge Sofa target brightness" becomes "Sofa bulb Target brightness".
- New: per-light Adaptive Brightness switch, manual suspension sensor, suspended-lights counter,
  room state and target, model and synchronisation diagnostics.
- No duplicates: brightness-only entities are not created for on/off lights.
- The bridge device is registered first; rooms and stand-alone lights are linked to it
  (`via_device_id` on Home Assistant 2026.10+, no deprecation warning).
- **Compatibility:** every entity that existed in v0.6.0 keeps its unique id, hence its entity id,
  history, statistics and automations. Nothing to migrate. Attributes are unchanged.

| Level | v0.6.0 (entity id kept on upgrade) | v0.7.0 friendly name | Device in v0.7.0 | Visibility |
|---|---|---|---|---|
| Global | `sensor.<bridge>_status` | Status | bridge | visible |
| Global | `sensor.<bridge>_lights_with_adaptive_lighting` | Adaptive Lighting - active lights | bridge | visible |
| Global | `sensor.<bridge>_lights_under_adaptive_brightness` | Adaptive Brightness - active lights | bridge | visible |
| Global | — (new) | Adaptive Brightness - suspended lights | bridge | visible |
| Global | `switch.<bridge>_adaptive_brightness` | Adaptive Brightness | bridge | visible |
| Global | `switch.<bridge>_bridge` | HomeKit bridge | bridge | configuration |
| Global | `binary_sensor.<bridge>_paired_with_apple_home` | Paired with Apple Home | bridge | diagnostic |
| Global | `sensor.<bridge>_connected_apple_devices` | Connected Apple devices | bridge | diagnostic, **now disabled by default** for new installs |
| Global | `button.<bridge>_reset_homekit_pairing` | Reset HomeKit pairing | bridge | configuration, disabled by default |
| Room | — (new) | Adaptive lighting (`sensor.<area>_adaptive_lighting`) | room | visible |
| Room | — (new) | Target brightness (`sensor.<area>_target_brightness`) | room | visible |
| Light | `binary_sensor.<bridge>_<light>_adaptive_lighting` | Adaptive Lighting | **light** (was bridge) | visible |
| Light | `sensor.<bridge>_<light>_target_brightness` | Target brightness | **light** (was bridge) | visible |
| Light | — (new) | Adaptive Brightness (switch) | light | visible |
| Light | — (new) | Manual suspension | light | visible |
| Diagnostic | — (new) | Model | light | diagnostic, disabled by default |
| Diagnostic | — (new) | Synchronisation | light | diagnostic, disabled by default |

## v0.6.0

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

## v0.5.0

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

## v0.4.0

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

## v0.3.0

- Fix lights that could not be turned off from Apple Home: iOS writes `On` as `0` / `1`
  (not `false` / `true`), and `0` was handled as a turn-on request.
- Tests and the end-to-end controller now send booleans exactly like iOS.

## v0.2.0

- Fix "Invalid handler specified" when adding the integration on recent Home Assistant
  releases: `async_extract_referenced_entity_ids` moved from `helpers.service` to
  `helpers.target`.
- Fix a crash at bridge start-up when the optional `base36` package (needed by HAP-python for
  the pairing QR code) is not installed: it is now a requirement, and a missing QR code is no
  longer fatal.
- The setup code and URI are logged at debug level while the bridge is unpaired.
- Tested on Home Assistant 2026.2.3, 2026.10.4 and 2026.11.3.

## v0.1.0

- First release: HomeKit bridge for Home Assistant lights with Apple Adaptive Lighting
  (protocol verified byte-for-byte against HAP-NodeJS).
- Automatic capability detection (Hue, Govee, any `light` with colour temperature),
  optional RGB emulation, per light limits and offset.
- Manual change detection (HomeKit, Home Assistant services, manufacturer apps).
- Persistent pairing, accessory ids and Adaptive Lighting schedules.
- Configuration UI, status entities, diagnostics, French and English translations.
