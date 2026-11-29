"""Byte-for-byte parity with HAP-NodeJS' AdaptiveLightingController.

HAP-NodeJS (Homebridge) is the reference implementation that is known to make
the Adaptive Lighting option appear in Apple Home. These tests feed the very
same control point writes to HAP-NodeJS (through ``hap_nodejs_harness``) and to
our Python port and require identical write responses, read responses,
supported-configuration values and computed colour temperatures.

The tests are skipped when node or the harness dependencies are unavailable:
run ``npm install`` in ``tests/hap_nodejs_harness`` to enable them.
"""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess

import pytest

from custom_components.adaptive_homekit.adaptive_lighting import (
    AdaptiveLightingController,
)

from .al_payloads import HOUR, Entry, build_disable, build_read, build_update, daily_curve, uint_le

HARNESS = Path(__file__).parent / "hap_nodejs_harness"
START = 1_764_000_000_000  # 2025-11-24
CT_IID = 3
BRIGHTNESS_IID = 4
ALL_IIDS = set(range(1, 8))

pytestmark = pytest.mark.skipif(
    shutil.which("node") is None or not (HARNESS / "node_modules" / "hap-nodejs").exists(),
    reason="node / hap-nodejs harness not installed",
)


def run_node(scenario: dict) -> dict:
    """Run the HAP-NodeJS harness."""
    result = subprocess.run(
        ["node", str(HARNESS / "harness.js"), json.dumps(scenario)],
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    )
    return json.loads(result.stdout)


def run_python(scenario: dict) -> dict:
    """Run the same scenario against the Python port."""
    clock = {"now": scenario["start"]}
    controller = AdaptiveLightingController(
        brightness_iid=lambda: BRIGHTNESS_IID,
        temperature_iid=lambda: CT_IID,
        valid_iids=lambda: ALL_IIDS,
        now_ms=lambda: clock["now"],
    )
    out: dict = {"writes": [], "temperatures": []}
    for write in scenario["writes"]:
        clock["now"] = write["at"]
        out["writes"].append(
            {"ok": True, "response": controller.handle_control_write(write["value"])}
        )
    out["supported"] = controller.supported_configuration()
    for sample in scenario["samples"]:
        clock["now"] = sample["at"]
        out["temperatures"].append(controller.compute_temperature(sample["brightness"]))
    clock["now"] = scenario.get("readAt", clock["now"])
    out["read"] = controller.read_control() if controller.active else None
    return out


def test_harness_iids_match_assumptions() -> None:
    """The harness assigns ColorTemperature=3 and Brightness=4."""
    iids = run_node({"start": START, "brightness": 50, "printIidsOnly": True})["iids"]
    assert iids["000000CE-0000-1000-8000-0026BB765291"] == CT_IID
    assert iids["00000008-0000-1000-8000-0026BB765291"] == BRIGHTNESS_IID


def _samples(start: int) -> list[dict]:
    samples = []
    brightness_values = [1, 10, 35, 50, 77, 100]
    for step in range(0, 22 * 60, 17):  # every 17 minutes for 22 hours
        samples.append(
            {
                "at": start + step * 60_000 + 1234,
                "brightness": brightness_values[step % len(brightness_values)],
            }
        )
    return samples


@pytest.mark.parametrize("with_id3", [False, True])
def test_enable_and_curve_evaluation_parity(with_id3: bool) -> None:
    """Enable AL with a realistic curve, sample a whole day."""
    payload = build_update(
        CT_IID,
        BRIGHTNESS_IID,
        START - 250,  # controller clock slightly behind ours
        daily_curve(),
        transition_id=bytes(range(16)),
        id3=b"\x01\x02\x03\x04" if with_id3 else None,
    )
    scenario = {
        "start": START,
        "brightness": 50,
        "writes": [{"at": START, "value": payload}],
        "samples": _samples(START),
        "readAt": START + 5 * HOUR + 42,
    }
    node = run_node(scenario)
    py = run_python(scenario)
    assert node["writes"][0]["ok"]
    assert py["writes"] == node["writes"]
    assert py["supported"] == node["supported"]
    assert py["temperatures"] == node["temperatures"]
    assert py["read"] == node["read"]


def test_read_request_parity() -> None:
    """A READ_CURRENT_VALUE_TRANSITION_CONFIGURATION write returns the curve."""
    payload = build_update(CT_IID, BRIGHTNESS_IID, START, daily_curve())
    scenario = {
        "start": START,
        "brightness": 30,
        "writes": [
            {"at": START, "value": payload},
            {"at": START + 1000, "value": build_read(CT_IID)},
        ],
        "samples": [],
    }
    node = run_node(scenario)
    py = run_python(scenario)
    assert node["writes"][1]["ok"]
    assert py["writes"] == node["writes"]


def test_renew_and_disable_parity() -> None:
    """Renewal by a home hub then explicit disable."""
    first = build_update(CT_IID, BRIGHTNESS_IID, START, daily_curve())
    renewed = build_update(
        CT_IID,
        BRIGHTNESS_IID,
        START + 20 * HOUR,
        [Entry(300, -0.5, 0, None), Entry(250, -0.6, HOUR, 0), Entry(350, -0.4, HOUR, 600_000)],
        update_interval=uint_le(120_000, 4),
        notify_threshold=uint_le(300_000, 4),
    )
    scenario = {
        "start": START,
        "brightness": 80,
        "writes": [
            {"at": START, "value": first},
            {"at": START + 20 * HOUR, "value": renewed},
        ],
        "samples": [
            {"at": START + 20 * HOUR + minute * 60_000, "brightness": 80}
            for minute in range(0, 150, 7)
        ],
        "readAt": START + 20 * HOUR + 90_000,
    }
    node = run_node(scenario)
    py = run_python(scenario)
    assert py["writes"] == node["writes"]
    assert py["temperatures"] == node["temperatures"]
    assert py["read"] == node["read"]

    disable = {
        "start": START,
        "brightness": 80,
        "writes": [
            {"at": START, "value": first},
            {"at": START + 10, "value": build_disable(CT_IID)},
        ],
        "samples": [{"at": START + 20, "brightness": 80}],
    }
    node = run_node(disable)
    py = run_python(disable)
    assert py["writes"] == node["writes"]
    assert py["temperatures"] == node["temperatures"] == [None]
    assert py["read"] is None and node["read"] is None
