# Changelog

## 1.0.0

- First release: HomeKit bridge for Home Assistant lights with Apple Adaptive Lighting
  (protocol verified byte-for-byte against HAP-NodeJS).
- Automatic capability detection (Hue, Govee, any `light` with colour temperature),
  optional RGB emulation, per light limits and offset.
- Manual change detection (HomeKit, Home Assistant services, manufacturer apps).
- Persistent pairing, accessory ids and Adaptive Lighting schedules.
- Configuration UI, status entities, diagnostics, French and English translations.
