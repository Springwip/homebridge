#!/usr/bin/env bash
# Full end-to-end test against a REAL Home Assistant instance and a REAL
# HomeKit controller (aiohomekit) talking HAP over TCP.
#
#   tests/e2e/run_e2e.sh <python-with-homeassistant> <python-with-aiohomekit>
#
# 1. starts Home Assistant with simulated Hue / Govee lights + this integration
# 2. pairs like an iPhone (setup code from the X-HM:// QR payload, read inside HA by the
#    test component; the integration never logs it — checked)
# 3. enables Adaptive Lighting exactly like Apple Home does, checks responses
# 4. restarts Home Assistant and checks Adaptive Lighting is still active
# 5. writes a manual colour temperature and checks Adaptive Lighting turns off
# 6. Adaptive Brightness (flat 37 % curve): off → on from HomeKit comes back at 37 %
set -euo pipefail
HA_PY=${1:?python interpreter with homeassistant installed}
CTRL_PY=${2:?python interpreter with aiohomekit installed}
HERE=$(cd "$(dirname "$0")" && pwd)
ROOT=$(cd "$HERE/../.." && pwd)
WORK=$(mktemp -d)
CONF=$WORK/config
LOG=$WORK/hass.log
ENTRY=01E2EADAPTIVEHOMEKIT0000001
PORT=21180
mkdir -p "$CONF/custom_components" "$CONF/.storage"
ln -s "$ROOT/custom_components/adaptive_homekit" "$CONF/custom_components/adaptive_homekit"
ln -s "$HERE/fakelight" "$CONF/custom_components/fakelight"
cat > "$CONF/configuration.yaml" <<YAML
homeassistant:
  name: E2E
  latitude: 46.2
  longitude: 6.1
  elevation: 400
  time_zone: Europe/Zurich
  unit_system: metric
  country: CH
http:
  server_port: 18123
logger:
  default: warning
  logs:
    custom_components.adaptive_homekit: debug
light:
  - platform: fakelight
YAML
NOW=$(date -u +%Y-%m-%dT%H:%M:%S.000000+00:00)
cat > "$CONF/.storage/core.config_entries" <<JSON
{"version":1,"minor_version":5,"key":"core.config_entries","data":{"entries":[
{"entry_id":"$ENTRY","version":1,"minor_version":2,"domain":"adaptive_homekit","title":"E2E Bridge",
"data":{"bridge_name":"E2E Bridge","port":$PORT},
"options":{"entities":["light.hue_ambiance","light.hue_color","light.govee_rgb"],"bridge_enabled":true,
"transition":0,"min_mired_delta":2,"detect_external_changes":true,"light_settings":{},
"adaptive_brightness":{"enabled":true,"global":{"mode":"curve","curve":[["00:00",37]]},"rooms":{},"lights":{}}},
"pref_disable_new_entities":false,"pref_disable_polling":false,"source":"user","unique_id":null,
"disabled_by":null,"created_at":"$NOW","modified_at":"$NOW","discovery_keys":{},"subentries":[]}]}}
JSON

start_ha() {
  : > "$LOG"
  (cd "$WORK" && exec "$HA_PY" -m homeassistant -c "$CONF") > "$LOG" 2>&1 &
  HA_PID=$!
  for _ in $(seq 1 90); do grep -q "started on port" "$LOG" && return 0; sleep 2; done
  echo "Home Assistant did not start"; tail -50 "$LOG"; exit 1
}
stop_ha() { kill "$HA_PID"; wait "$HA_PID" 2>/dev/null || true; }
trap 'stop_ha 2>/dev/null || true; echo "logs: $LOG"' EXIT

rm -f "$CONF/.e2e_setup_uri"
start_ha
for _ in $(seq 1 60); do [ -s "$CONF/.e2e_setup_uri" ] && break; sleep 1; done
URI=$(cat "$CONF/.e2e_setup_uri")
if grep -q "X-HM://\|setup code [0-9]" "$LOG"; then echo "FAIL: setup code in the logs"; exit 1; fi
rm -f "$HERE/.e2e_pairing.json"
"$CTRL_PY" "$HERE/hap_controller_e2e.py" pair --port $PORT \
  --state "$CONF/.storage/adaptive_homekit.$ENTRY.hap.json" --setup-uri "$URI"
stop_ha; start_ha
"$CTRL_PY" "$HERE/hap_controller_e2e.py" check --manual --expect-brightness 37 --port $PORT
if grep -q "Detected blocking call" "$LOG"; then echo "FAIL: blocking call in event loop"; exit 1; fi
if grep -qE "Error adding entit|Not adding entity|adaptive_homekit.*(deprecated|Traceback)" "$LOG"; then
  echo "FAIL: entity setup errors"; grep -E "Error adding|Not adding|deprecated" "$LOG"; exit 1
fi
stop_ha
# 7. entity organisation: global entities on the bridge, one device per light, diagnostics disabled
"$HA_PY" - "$CONF/.storage" "$ENTRY" <<'PY'
import json, sys
storage, entry = sys.argv[1:]
ents = [e for e in json.load(open(f"{storage}/core.entity_registry"))["data"]["entities"]
        if e["platform"] == "adaptive_homekit"]
devs = {d["id"]: d for d in json.load(open(f"{storage}/core.device_registry"))["data"]["devices"]}
by_key = {e["unique_id"].removeprefix(entry + "_"): e for e in ents}
bridge = next(i for i, d in devs.items() if ["adaptive_homekit", entry] in d["identifiers"])
for key in ("status", "adaptive_count", "brightness_controlled", "adaptive_brightness", "paired"):
    assert devs[by_key[key]["device_id"]]["id"] == bridge, key
light_dev = by_key["brightness_light_hue_ambiance"]["device_id"]
assert light_dev != bridge and devs[light_dev]["name"], devs[light_dev]
for key in ("model_light_hue_ambiance", "sync_light_hue_ambiance", "connected_controllers"):
    assert by_key[key]["disabled_by"] == "integration" and by_key[key]["entity_category"] == "diagnostic", key
print(f"entities OK: {len(ents)} entities, {len({e['device_id'] for e in ents})} devices")
PY
trap - EXIT
echo "E2E OK (logs: $LOG)"
