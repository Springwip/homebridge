# Changelog

## 1.0.1

- Fix "Invalid handler specified" when adding the integration on recent Home Assistant
  releases: `async_extract_referenced_entity_ids` moved from `helpers.service` to
  `helpers.target`.
- Fix a crash at bridge start-up when the optional `base36` package (needed by HAP-python for
  the pairing QR code) is not installed: it is now a requirement, and a missing QR code is no
  longer fatal.
- The setup code and URI are logged at debug level while the bridge is unpaired.
- Tested on Home Assistant 2026.2.3, 2026.10.4 and 2026.11.3.

## 1.0.0

- First release: HomeKit bridge for Home Assistant lights with Apple Adaptive Lighting
  (protocol verified byte-for-byte against HAP-NodeJS).
- Automatic capability detection (Hue, Govee, any `light` with colour temperature),
  optional RGB emulation, per light limits and offset.
- Manual change detection (HomeKit, Home Assistant services, manufacturer apps).
- Persistent pairing, accessory ids and Adaptive Lighting schedules.
- Configuration UI, status entities, diagnostics, French and English translations.
