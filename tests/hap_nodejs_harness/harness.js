// Reference harness: runs HAP-NodeJS' AdaptiveLightingController on a scenario
// described as JSON (argv[2]) and prints the observable results as JSON.
//
// Used by tests/test_hap_nodejs_parity.py to verify that the Python port
// produces byte-identical HAP payloads and identical colour temperatures.
// Requires `npm install` in this directory (hap-nodejs is a dev-only
// dependency; it is NOT needed at runtime by the Home Assistant integration).
"use strict";

const scenario = JSON.parse(process.argv[2]);
let now = scenario.start;
Date.now = () => now;

const hap = require("hap-nodejs");
const { Service, Characteristic, AdaptiveLightingController } = hap;

const lightbulb = new Service.Lightbulb("Light");
lightbulb.addCharacteristic(Characteristic.ColorTemperature);
const brightness = lightbulb.getCharacteristic(Characteristic.Brightness);
brightness.value = scenario.brightness;

const controller = new AdaptiveLightingController(lightbulb, {
  controllerMode: 1, // AUTOMATIC: the controller computes the temperature
});
controller.configureServices();

let iid = 1;
const iids = {};
for (const characteristic of lightbulb.characteristics) {
  characteristic.iid = iid++;
  iids[characteristic.UUID] = characteristic.iid;
}

const temperature = lightbulb.getCharacteristic(Characteristic.ColorTemperature);
const control = lightbulb.getCharacteristic(Characteristic.CharacteristicValueTransitionControl);
const supported = lightbulb.getCharacteristic(
  Characteristic.SupportedCharacteristicValueTransitionConfiguration,
);

async function main() {
  const out = { iids, writes: [], temperatures: [] };
  if (scenario.printIidsOnly) {
    console.log(JSON.stringify(out));
    return;
  }
  for (const write of scenario.writes) {
    now = write.at;
    try {
      const response = await control.handleSetRequest(write.value);
      out.writes.push({ ok: true, response });
    } catch (error) {
      out.writes.push({ ok: false, error: String(error) });
    }
  }
  out.supported = await supported.handleGetRequest();
  for (const sample of scenario.samples) {
    now = sample.at;
    brightness.value = sample.brightness;
    if (!controller.isAdaptiveLightingActive()) {
      out.temperatures.push(null);
      continue;
    }
    // past the end of the curve HAP-NodeJS disables AL on its next (non dry) run
    if (controller.getCurrentAdaptiveLightingTransitionPoint() === undefined) {
      out.temperatures.push(null);
      continue;
    }
    // dry run: computes the temperature for "now" without rescheduling
    controller.scheduleNextUpdate(true);
    out.temperatures.push(controller.isAdaptiveLightingActive() ? temperature.value : null);
  }
  now = scenario.readAt ?? now;
  out.read = controller.isAdaptiveLightingActive() ? await control.handleGetRequest() : null;
  controller.disableAdaptiveLighting();
  console.log(JSON.stringify(out));
}

main().then(() => process.exit(0), (error) => {
  console.error(error);
  process.exit(1);
});
