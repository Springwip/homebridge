# Architecture and technical choices

## 1. Existing solutions

| Option | Adaptive Lighting? | Verdict |
|---|---|---|
| **Home Assistant's built-in HomeKit Bridge** (`homekit`) | **No.** Checked in the Home Assistant 2026.2.3 source: `type_lights.py` exposes neither `CharacteristicValueTransitionControl` (0x143), nor `SupportedCharacteristicValueTransitionConfiguration` (0x144), nor `CharacteristicValueActiveTransitionCount` (0x24B). The integration contains no occurrence of "transition" or "adaptive". | Cannot be extended without modifying Home Assistant core (excluded by the requirements). |
| **HAP-NodeJS / Homebridge** (`AdaptiveLightingController`) | **Yes.** Reference implementation obtained by reverse engineering, used by thousands of Homebridge plugins; the option appears in Apple Home. | Excellent reference, but requires a second runtime (Node.js), an add-on or a separate container, a WebSocket/REST connection to Home Assistant with a token, and two configurations to maintain. |
| **Home Assistant add-on** (Homebridge + HA plugin) | Yes (through HAP-NodeJS). | Does not work on "Container" / "Core" installations; not installable through HACS; extra network hop. |
| **HAP-python (pyhap)** | No Adaptive Lighting controller provided. However the library already knows the 3 characteristics (`TransitionControl`, `SupportedTransitionConfiguration`, `ActiveTransitionCount`), supports the `tlv8` format and **write responses** (`"r": true`, `wr` permission), which the protocol requires. It is the library already used by the built-in HomeKit integration (Home Assistant pins `HAP-python==5.0.0`). | **Chosen**: no new dependency, everything runs inside the Home Assistant process. The missing controller is implemented here. |
| **Proxy-alt/hap-bridge** | Yes, its own port of the HAP-NodeJS logic (`transition.py`). | Same architecture as the one chosen here (HA integration + HAP-python), which supports the choice. Very young project (≈ 3 weeks, 0 stars on 2026-11-29), very broad scope (cameras, HKSV, TVs…), largely AI-written. No parity check against HAP-NodeJS. Not used as a dependency. |

HAP-python limitation to be aware of: its TLV8 decoder concatenates repeated tags and cannot decode
the **lists** (`0x00 0x00` separator) used by the transition curve. A dedicated decoder is provided
(`tlv.py`). Another one: any exception raised in a `setter` is returned to the controller with
status `-70402`, whereas HAP-NodeJS returns `-70410` for some refused requests. This has no
practical consequence: in both cases the request is refused and the current state is kept.

## 2. Chosen architecture

```
              Apple Home (iPhone, iPad, Mac)              home hub (HomePod / Apple TV)
                         │  HAP over TCP + mDNS (_hap._tcp), local network only
                         ▼
┌──────────────────────── Home Assistant (single process) ────────────────────────────┐
│  custom_components/adaptive_homekit                                                  │
│                                                                                      │
│  bridge.py ── HAP-python AccessoryDriver (dedicated port, Home Assistant's zeroconf) │
│     │         Bridge (aid 1) ── LightAccessory × N (stable aids)                     │
│     │                                                                                │
│     ├─ listens to state_changed of the exposed lights    (push, no polling)          │
│     ├─ listens to call_service light.turn_on/toggle      (manual change detection)   │
│     └─ storage.py: aid / iid / AL schedules / capabilities (.storage/)               │
│                                                                                      │
│  accessory.py ── Lightbulb service: On, Brightness, ColorTemperature, Hue, Sat       │
│     │            + 0x143 / 0x144 / 0x24B when the light supports it                  │
│     └─ adaptive_lighting.py: protocol (TLV8), curve, temperature computation         │
│                                                                                      │
│  light.turn_on / light.turn_off ──► Hue, Govee, Zigbee, … integrations               │
└──────────────────────────────────────────────────────────────────────────────────────┘
```

* `adaptive_lighting.py` is **independent** of Home Assistant and HAP-python. It is a faithful port
  of HAP-NodeJS' `AdaptiveLightingController`, aligned with the recent fixes of its main branch
  (clock set back, first point in the future, zero-length segments, real width of integers,
  single-point curve refused, malformed request ⇒ deactivation).
* `tests/test_hap_nodejs_parity.py` runs **HAP-NodeJS itself** (through Node.js) on the same
  requests and requires **byte-for-byte identical** responses and the same temperatures over a full
  simulated day, for 6 brightness levels.

## 3. The Adaptive Lighting protocol (summary)

1. The `Lightbulb` service exposes `Brightness` + `ColorTemperature` + the three transition
   characteristics. This is what makes the option appear in the light's settings.
2. `SupportedCharacteristicValueTransitionConfiguration` (read) gives the iids of brightness
   (type 1) and colour temperature (type 2).
3. When enabled, Apple Home writes to `CharacteristicValueTransitionControl` (write **with
   response**) a ~24 h curve: points (temperature in mired, brightness adjustment factor, offset,
   duration), brightness multiplier range, update interval (≈ 60 s) and notification threshold
   (≈ 10 min). The home hub renews the curve every day.
4. The accessory answers with the transition identifier and sets `ActiveTransitionCount` to 1.
5. Every interval: `temperature = value(t) + factor(t) × clamp(brightness, min, max)`, bounded to
   the light's range, then sent to the light. Event notifications to Apple devices are limited to
   the requested threshold.
6. A manual write to `ColorTemperature`, `Hue` or `Saturation` (or a disable request, or the end of
   the curve) ends the transition (`ActiveTransitionCount` = 0).

## 4. Avoiding loops and recognising manual changes

| Source of the change | Detection | Effect |
|---|---|---|
| Apple Home / Siri / HomeKit scenes | write to `ColorTemperature`, `Hue`, `Saturation` | AL turned off (like a native bulb) |
| Home Assistant (UI, automations, scripts, scenes, voice assistants) | `call_service` event `light.turn_on`/`toggle` carrying colour data (`color_temp_kelvin`, `hs_color`, `rgb_color`, `xy_color`, `effect`, …), targets resolved (entities, devices, areas, floors, labels, groups) | AL turned off |
| Hue / Govee app, remote (state reported by the integration) | `state_changed`: colour mode change, or temperature different from the value sent (3 % / 6 mired tolerance), outside a 15 s grace window after our own commands | AL turned off (can be disabled) |
| Commands sent by the bridge itself | dedicated `Context` per command + comparison with the expected value (mired rounding of bulbs tolerated) | ignored |
| Brightness only (Home Assistant or HomeKit) | — | AL kept, temperature recomputed immediately |
| Turned on outside HomeKit | `off → on` transition | adaptive temperature applied immediately |

The *parent* context is deliberately not treated as "internal": an automation triggered by one of
our updates that then changes the colour is a manual change.

## 5. Reliability

* **Stable identity**: aids are allocated once per entity (key = entity registry id, which
  survives renames) and iids are persisted per (service, characteristic). Adding capabilities
  never renumbers the rest; Apple Home keeps rooms, names and automations.
* **Restarts**: the active curve is persisted and restored (when still valid); the HAP pairing
  keys are in `.storage/adaptive_homekit.<entry>.hap.json`. Restored lights are started
  progressively (groups every 0.5 s, over at most 15 s) so as not to flood a Hue bridge.
* **Light not loaded at startup**: the accessory is built from cached capabilities, so it does not
  disappear from Apple Home; it is updated as soon as the entity shows up.
* **Light unavailable**: no command is sent, AL keeps following the clock; on reconnection the
  current temperature is applied immediately.
* **Minimal traffic**: no command when the change is below `min_mired_delta`; no command to a light
  that is off; a single command (brightness + temperature) for an adjustment made from HomeKit.
* **I/O**: no file read/write in the event loop (verified on a real instance: no
  "Detected blocking call" warning).

## 6. Adaptive Brightness

```
 options (config entry)                     Home Assistant registries
 adaptive_brightness: {enabled, global,     area of entity / of its device
                       rooms{area_id},              │
                       lights{entity_id}}           ▼
            │                          bridge.light_area()  (manual > entity > device)
            ▼                                       │
 brightness_profiles.resolve_profile() ◄────────────┘
   light > function > room > global  ──►  EffectiveProfile.target(Conditions)
            │                              solar base | curve → × factor → limits → [1,100]
            │                              (Conditions: local time + sun, see §9)
            ▼
 adaptive_brightness.LightBrightnessController   (one per light, owned by its accessory)
   turn on / continuous / suspension / classification of changes
            │ send_brightness()
            ▼
 accessory.LightAccessory  ── one light.turn_on: brightness + AL colour temperature + transition
```

* **Pure engine.** `brightness_curve.py` and `brightness_profiles.py` do not depend on Home
  Assistant and are fully unit tested. The curve uses local wall-clock minutes, so it is
  deterministic across daylight saving time changes.
* **Partial profiles.** Every level stores only its overrides. Resolution walks light → room →
  global → defaults field by field and records where each value comes from, so editing a parent
  never touches a child. The level reported for a light is the most specific level that has
  any override.
* **One command channel.** Both engines send through the accessory. A brightness command
  includes the Adaptive Lighting colour temperature for the new brightness, with the same
  transition. While a brightness fade runs, Adaptive Lighting resends the brightness target with
  the time left instead of interrupting it, and its "external change" detection tolerates the
  intermediate colour values for the duration of the fade.
* **Classifying commands.** Own commands are recognised by their `Context` and by the expected
  value or fade range (intermediate values are reported during transitions). `light.turn_on`
  calls are seen on the event bus before they run: those carrying brightness are classified by
  `context.user_id` (user vs automation). Brightness changes with no service call come from
  outside Home Assistant.
* **Scheduling.** One periodic timer per bridge (`interval`). Each cycle queues the lights that
  are away from their target (FIFO, each light once); one timer serves the queue in batches
  every 0.25 s, sized so that the whole queue is served within 8 s (at most 5 a batch: 20
  commands a second per bridge). A new cycle never cancels the queue, so every light is served
  whatever the number of lights and the interval. The target is computed when the command is
  sent, not when the light was queued. A light that is off or unavailable gets no command.
  Lights without native transitions move by at most `max_step` per evaluation.
* **One automatic command at a time per light.** While an automatic command (Adaptive Lighting
  or Brightness) of a light has not completed, the next update of that light is deferred and
  recomputed when it completes. Commands from HomeKit are sent at once; if a slow automatic
  command completes after one of them, the HomeKit command is sent again.
* **Persistence.** Profiles live in the config entry options. Suspensions are stored in
  `.storage` and restored after a restart. A suspension ends at its expiry or at the next turn
  on. Turn on is detected as the turn on itself (OFF → ON), so it also works if the light was
  switched off while Home Assistant was not running.
* **Live configuration.** When only Adaptive Brightness options change, they are applied without
  reloading the entry, so the HomeKit server is not restarted.
* **Migration.** Config entry 1.1 → 1.2 adds the Adaptive Brightness section (disabled) and keeps
  every existing option; 1.2 → 1.3 prepares the solar engine (§9); 1.3 → 1.4 groups the settings
  of each light (§10).

## 7. Device Intelligence

```
 device registry (manufacturer, model, model_id, hw/sw)   entity attributes (modes, K range, effects)
                 └──────────────┬──────────────────────────────────┘
                     DeviceIdentity + reported values (confidence: reported)
                                │
                 catalog.Catalog.match()  ← device_library.json (bundled)
                                │            ← newer copy downloaded from the repository (optional)
                                │            ← models added by the user
                 exact / probable / ambiguous (candidates) / unknown
                                │
 user decisions (store adaptive_homekit.device_library): chosen model, validation,
 corrections, "unknown" marks           ─── never touched by brightness profiles
                                │
          hardware.merge_hardware(): user > reported > documented, conflicts kept,
          efficacy computed; every value = (value, confidence, source, quote)
                                │
             HardwareLimits (lumens, min level, strip?) → Adaptive Brightness step 4/5
```

* **Strict separation.** Layer A, the hardware (`device_library.py`, its own store), is
  independent from layer B, functions, layer C, rooms, and layer D, individual preferences
  (all three in `brightness_profiles.py`, config entry options). Hardware never overwrites a
  preference, and a profile change never alters hardware data.
* **No arbitrary choice.** Equal scores give an *ambiguous* result with every candidate. A
  reference of another manufacturer is never accepted. Identifiers are compared without case,
  accents or punctuation (some devices report control characters in their model string).
* **Library format.** One entry per exact reference, with `model_numbers` (official references,
  12NC, article numbers) and `ha_identifiers` (strings integrations report). Characteristics are
  `{value, source, quote[, confidence]}`; confidence is derived from the source domain when not
  given.
* **Online refresh.** A GET of a fixed URL with a generic User-Agent, a 20 s timeout and a 2 MB
  limit. The format is validated, and the copy is used only if its version is newer than the
  bundled one. It is never triggered when every light is identified, at most once a week
  otherwise, and can be disabled. Any failure leaves the bundled library in use.
* **Calibration.** A pure function (`brightness_profiles.calibrate`) with explicit notes (linear
  approximation, colour mode, no data, light too weak, strip). The estimated flux is exposed as
  `estimated_lumens` and never as a measurement.

## 8. Entity organisation

```
 bridge device (global)          status, counters, master switches, pairing (diagnostic/config)
   ├── room device × area        adaptive state, target brightness      (suggested_area = area)
   └── light device (fallback)   only for a light without a device of its own
 light's own device (Hue, ZHA…)  per-light entities + diagnostics       (Entity.device_entry)
```

* **Levels.** `entity.py` holds the three device builders and two base classes:
  `AdaptiveHomeKitEntity` (bridge-wide updates) and `LightEntity` (also refreshed by
  `SIGNAL_LIGHT_UPDATED` for its light only, so a single light change does not rewrite every
  entity).
* **Attaching to another integration's device.** Per-light entities set `Entity.device_entry`
  to the light's device, the mechanism Home Assistant's own helpers use to link to a source
  device. Unlike a `DeviceInfo` with the other integration's identifiers, it neither modifies
  that device nor adds our config entry to it, and it works with the per-config-entry device
  registry of Home Assistant 2026.10+.
* **Bridge first.** The bridge device is created in `async_setup_entry` before the platforms, so
  rooms and fallback light devices can reference it (`via_device_id`).
* **Stable ids.** Unique ids are `<entry_id>_<key>` and never change. The first keys (`status`,
  `adaptive_count`, `brightness_controlled`, `adaptive_brightness`, `bridge_enabled`, `paired`,
  `connected_controllers`, `reset_pairing`, `adaptive_<light>`, `brightness_<light>`) are kept
  across upgrades, so the entity registry keeps their entity ids; the others are
  `brightness_suspended`,
  `room_state_<area_id>`, `room_target_<area_id>`, `light_ab_<light>`, `suspended_<light>`,
  `model_<light>`, `sync_<light>`. Room keys use the area id, so renaming an area does not
  create new entities.
* **Room entity ids.** The room device is named after its area. Home Assistant 2026.10+ prefixes
  generated entity ids with the area, which would give `sensor.living_room_living_room_…`; room
  entities therefore request `sensor.<area>_<object>` explicitly (used only when first
  registered).
* **Room state.** `bridge.room_status()` aggregates: `active` when every compatible light is
  under Adaptive Lighting or Adaptive Brightness, `partial` when only some are, `suspended` when
  none is but some are suspended, `inactive` otherwise.
* **Synchronisation.** The accessory records its last command and last error (without the
  entity id). `sync_state()` is derived from the controller and the light state, with no
  extra polling.

## 9. Solar Adaptive Brightness

### Architecture

```
 sun.sun (Sun integration) ─┐                      HA location (lat/lon/elevation)
                            ├─ sun_provider.SunProvider ─┘   astral (local computation)
 sun_source: auto / sun_entity / computed      │
                                               ▼
                        Conditions(local time, SunPosition | None)
                                               │
 config ─► brightness_profiles.resolve_profile() ─► EffectiveProfile.target(Conditions)
             engine fields:   light > function > builtin > room > global
             ambience:        light > room > global        (the room's needs)
             environment:     room > global                (windows, orientation…)
             behaviour:       light > function > builtin   (factor, solar response, night)
             limits:          room ∩ function, function floor wins, light replaces
                                               │
   1 base:  solar — evening + (day − evening) × daylight, blended to night by the clock
            curve — hourly curve (curve mode, or sun unavailable: fallback)
   2 × factor   3 limits   4 calibration (lumens, confidence reported)   5 device [min, 100]
```

* **One place.** `brightness_profiles.py` resolves profiles and computes the target; nothing
  else does arithmetic on brightness. Each factor and limit is applied once, and the
  `BrightnessTarget` keeps every step (`as_dict()` → `computation` attribute, diagnostics, UI).
* **Pure and testable.** `solar.py` (sun position and events through `astral`, daylight estimate,
  room exposure, light-sensor scale) and `brightness_profiles.py` have no Home Assistant
  import. `sun_provider.py` and `lux_provider.py` are the only adapters.
* **Elevation, not events.** Daylight is `smoothstep((elevation + 6) / (full + 6))`, from civil
  twilight (−6°) to the full-daylight elevation (30°, configurable). Sunrise and sunset are not
  switching points. Seasons follow from the elevation. Polar day and night only lose the
  events, never the computation.
* **Night by the clock.** People sleep by the clock, not by the sun: the night weight uses
  wall-clock hours with a smoothstep ramp. In winter the evening level therefore starts at dusk
  (≈ 17:30) and the night level at bedtime, not at sunset.
* **Light sensors.** `lux_provider.py` reads and validates the sensor named by a profile
  (`lux_sensor`, an environment field: room > global) and returns a `LuxReading`, or a note
  explaining why the sun estimate is used. `solar.daylight_from_lux` turns it into the same
  `DaylightEstimate` (`source="lux"`): `smoothstep(log10(lux / 10) / log10(full / 10))`.
  Outdoor readings keep the room's windows / orientation / exposure; indoor readings only the
  sensitivity. Placement and *full daylight* level count only when set at the same level as the
  sensor; otherwise a room's own sensor is indoor and the house's is outdoor. **Indoor feedback**:
  the provider knows which exposed lights use each indoor sensor (cached with the profiles) and
  only takes a value when all are off and the last one went off at least 60 s earlier (the
  bridge reports `light_off`); readings are taken at each cycle and at each target computation.
  Forecasts (day charts) never use a sensor.
* **Sun / sensor fusion** (`solar.py`, only when the sun's position is known): a kept indoor
  reading stores the sun's part (`elevation_daylight`) when it was taken and `follow_sun`
  scales it by `sun_now / sun_then` (or shifts it by the difference when `sun_then` < 0.1),
  for at most 4 h (1 h without sun data); below civil twilight any measured daylight is 0;
  `lux_implausible` rejects an outdoor reading ≤ 10 lx with the sun ≥ 10° (the profile then
  uses the sun estimate and keeps the note).
* **Rooms.** Orientation uses the azimuth: factor `0.6 + 0.4 × facing × exposure` when the sun is
  up, 1 when the orientation is unknown. No windows: no daylight. This is an estimate that is
  documented as such, never a lux value; a light sensor provides the same `DaylightEstimate`
  with `source="lux"` (above).
* **Functions.** Eight built-in functions (`FUNCTION_DEFAULTS`) act through factor, floor / cap,
  solar response and night behaviour (`follow`, `keep`, `minimum`). They never set the room's
  levels, so the main and the ambient light of a room share the room's needs and differ only by
  their use.
* **Hardware.** Calibration (opt-in) converts the level into a share of a reference flux from
  documented lumens. The lumen confidence (user, reported, official, retailer, community, estimated…) is reported
  with the result. Hardware never changes preferences; only the device's documented minimum
  limits the final value.
* **Sun data.** The Sun integration is read first (`after_dependencies: sun`). Otherwise the
  position is computed from the same coordinates, which is also used for the day charts, since
  `sun.sun` only knows the present. Diagnostics contain the elevation and phase only, never
  coordinates or event times.
* **Migration 1.2 → 1.3.** `ceiling` → `main`, `led_strip` → `decorative`. The global level
  becomes solar (its curve is the fallback). Rooms, functions and lights with their own curve keep
  it in curve mode, since that choice was explicit.

## 10. Modules, data flow and caches

### Modules and responsibilities

| Layer | Module | Responsibility |
|---|---|---|
| HomeKit protocol (pure) | `adaptive_lighting.py`, `tlv.py` | Apple Adaptive Lighting, byte-for-byte HAP-NodeJS parity (untouched) |
| Pure computations | `brightness_curve.py`, `brightness_profiles.py`, `solar.py`, `hardware.py`, `catalog.py` | curves, the **single** profile resolver and target computation, sun / daylight, hardware merge, identification |
| HomeKit ⇄ Home Assistant | `bridge.py` | HAP server, pairing, accessory lifecycle, event routing, caches |
| | `accessory.py` | one light: HomeKit characteristics, the **single command channel**, Adaptive Lighting loop |
| | `interventions.py` | **shared by both engines**: what was sent to each light (`CommandTracker`) and the classification of every change (ours / manual, with its source) |
| Adaptive Brightness | `adaptive_brightness.py`, `sun_provider.py`, `lux_provider.py` | per light controller (modes, suspension), sun data, light sensors |
| Hardware | `device_library.py` | identification and documented characteristics (cached), never preferences |
| State shown to users | `status.py`, `entity.py`, `sensor.py`, `binary_sensor.py`, `switch.py`, `button.py`, `diagnostics.py` | aggregates computed once; entities on bridge / room / light devices |
| Configuration | `options.py`, `config_flow.py`, `brightness_flow*.py`, `device_flow.py` | layout of the options and migrations; configuration screens |
| Persistence | `storage.py` | aids / iids, AL schedules, capabilities, suspensions; repaired (valid ids kept) if damaged |
| Home Assistant helpers | `helpers.py` | service targets, device of an entity (child devices), names accepted by iOS |

There are no circular imports: the pure modules import nothing from Home
Assistant, and `bridge` → `accessory` → controllers → `interventions` go one way.

### Events and data flow

```
 light state_changed ──► bridge ──► accessory.async_update_state
                                      ├─ interventions: external colour / brightness change?
                                      │     → AL off (colour) / AB suspended (brightness)
                                      ├─ turned on → one command: AB brightness + AL temperature
                                      └─ dispatch: this light's entities now, summaries coalesced (1 s)
 light.turn_on call ──► bridge ──► interventions.from_service_call (user / automation / kept control)
 HomeKit write ───────► accessory ─► interventions.from_homekit ─► one light.turn_on
 AL timer (per light, Apple's cadence) ─► accessory._apply_adaptive ─┐
 AB tick (bridge) ─► queue ─► batches every 0.25 s ─► controller.continuous ─┴► accessory command channel
```

Both engines send through the accessory, record what they sent in the same
tracker, and are told about manual changes by the same classifier. They keep
their own decisions: Adaptive Lighting owns the colour temperature, Adaptive
Brightness the intensity. A brightness command carries Adaptive Lighting's
temperature for the new level; an Adaptive Lighting update during a
brightness fade resends the fade target with the time left.

### Caches (what is not recomputed)

| Cached | Invalidated by |
|---|---|
| effective profile and room of each light (`bridge`) | options change, entity / device registry update |
| Adaptive Brightness view of the options (`bridge`) | options change |
| hardware identification of each light (`device_library`) | decisions, catalogue refresh, registry update, change of the light's capability attributes |
| current sun conditions (`sun_provider`) | 30 s, or a new `sun.sun` state |

Each profile is therefore resolved once per light, not once per computation. Each cycle
refreshes only the entities whose value depends on the time (signal `tick`); a light's entities
are refreshed once per event loop iteration, global and room entities once per second at most.
Measurements for 50 to 200 lights: [`PERFORMANCE.md`](PERFORMANCE.md).

### Options (configuration 1.4)

`options.py` documents and owns the layout: bridge settings, `lights` (every
setting of a light: HomeKit / Adaptive Lighting keys and Adaptive Brightness
keys, which do not overlap), and `adaptive_brightness` (shared profiles:
global, rooms, functions). Only HomeKit-side changes reload the entry;
Adaptive Brightness changes are applied live. Migrations run in sequence
(1.1 → 1.2 → 1.3 → 1.4) and are tested from every older version.

### Remaining limits

* Home Assistant 2026.10 or newer is required. Forms and service schemas use
  `probatio`, Home Assistant's validation library since 2026.9 (voluptuous is no
  longer used by Home Assistant itself); a test serialises every form exactly as
  the frontend does.
* `adaptive_lighting._parse_update` stays long (complexity D) on purpose: it
  mirrors HAP-NodeJS for parity.

