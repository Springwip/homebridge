#!/usr/bin/env bash
# Large installation on a REAL Home Assistant: 200 real LightEntity objects on
# two bridges (100 + 100, HomeKit allows 149 per bridge), Adaptive Brightness
# every 10 s, commands answered in 25–75 ms (10 lights in 3 s), every light put
# back to 20 % every 30 s. Prints CPU, memory, event loop lag and, per round,
# the lights served and the time until the last one.
#
#   tests/e2e/run_scale.sh <python-with-homeassistant> [integration dir] [seconds] [lights]
set -euo pipefail
HA_PY=${1:?python interpreter with homeassistant installed}
HERE=$(cd "$(dirname "$0")" && pwd)
ROOT=$(cd "$HERE/../.." && pwd)
INTEGRATION=$(cd "${2:-$ROOT/custom_components/adaptive_homekit}" && pwd)
DURATION=${3:-140}
COUNT=${4:-200}
WORK=$(mktemp -d)
CONF=$WORK/config
mkdir -p "$CONF/custom_components" "$CONF/.storage"
ln -s "$INTEGRATION" "$CONF/custom_components/adaptive_homekit"
ln -s "$HERE/scalelight" "$CONF/custom_components/scalelight"
cat > "$CONF/configuration.yaml" <<YAML
homeassistant:
  name: Scale
  latitude: 46.2
  longitude: 6.1
  elevation: 400
  time_zone: Europe/Zurich
  unit_system: metric
  country: CH
http:
  server_port: 18124
logger:
  default: warning
  logs:
    custom_components.adaptive_homekit: info
light:
  - platform: scalelight
    count: $COUNT
    latency_ms: 50
    slow: 10
    reset: 30
YAML
NOW=$(date -u +%Y-%m-%dT%H:%M:%S.000000+00:00)
entry() {  # id port first last
  local ids
  ids=$(seq -s, "$3" "$4" | sed 's/\([0-9]\+\)/"light.scale_\1"/g')
  cat <<JSON
{"entry_id":"$1","version":1,"minor_version":4,"domain":"adaptive_homekit","title":"Scale $2",
"data":{"bridge_name":"Scale $2","port":$2},
"options":{"entities":[$ids],"bridge_enabled":true,"transition":0,"min_mired_delta":2,
"detect_external_changes":false,"light_settings":{},
"adaptive_brightness":{"enabled":true,"global":{"mode":"curve","curve":[["00:00",60]],"interval":10,"transition":5},"rooms":{},"lights":{}}},
"pref_disable_new_entities":false,"pref_disable_polling":false,"source":"user","unique_id":null,
"disabled_by":null,"created_at":"$NOW","modified_at":"$NOW","discovery_keys":{},"subentries":[]}
JSON
}
HALF=$((COUNT / 2))
if [ "$COUNT" -le 149 ]; then ENTRIES=$(entry 01SCALEBRIDGE0000000000001 21190 0 $((COUNT - 1)))
else ENTRIES="$(entry 01SCALEBRIDGE0000000000001 21190 0 $((HALF - 1))),$(entry 01SCALEBRIDGE0000000000002 21191 $HALF $((COUNT - 1)))"; fi
echo "{\"version\":1,\"minor_version\":5,\"key\":\"core.config_entries\",\"data\":{\"entries\":[$ENTRIES]}}" \
  > "$CONF/.storage/core.config_entries"

cpu() { awk '{print $14 + $15}' "/proc/$1/stat"; }
(cd "$WORK" && exec "$HA_PY" ${HA_PY_FLAGS:-} -m homeassistant -c "$CONF") > "$WORK/hass.log" 2>&1 &
PID=$!
trap 'kill $PID 2>/dev/null; wait $PID 2>/dev/null || true' EXIT
START=$(date +%s.%N)
for _ in $(seq 1 120); do
  [ "$(grep -c "started on port" "$WORK/hass.log" || true)" -ge "$([ "$COUNT" -le 149 ] && echo 1 || echo 2)" ] && break
  sleep 1
done
echo "started in $(echo "$(date +%s.%N) - $START" | bc) s"
sleep 20
CPU0=$(cpu $PID); T0=$(date +%s.%N)
sleep "$DURATION"
CPU1=$(cpu $PID); T1=$(date +%s.%N)
HZ=$(getconf CLK_TCK)
echo "CPU: $(echo "scale=1; 100 * ($CPU1 - $CPU0) / $HZ / ($T1 - $T0)" | bc) % of one core over $DURATION s"
echo "RSS: $(awk '/VmRSS/{print $2/1024 " MB"}' /proc/$PID/status)"
cat "$CONF/.scale_stats.json"; echo
grep -E "Detected blocking|ERROR.*adaptive_homekit|WARNING.*adaptive_homekit" "$WORK/hass.log" | head -5 || true
