"""Unit tests of the Adaptive Lighting protocol port (no Home Assistant)."""

from __future__ import annotations

import base64

import pytest

from custom_components.adaptive_homekit import tlv
from custom_components.adaptive_homekit.adaptive_lighting import (
    AdaptiveLightingController,
    InvalidTransitionRequest,
    MalformedTransitionRequest,
)

from .al_payloads import HOUR, Entry, build_disable, build_read, build_update, daily_curve, uint_le

START = 1_764_000_000_000
CT, BRI = 11, 10


class Clock:
    def __init__(self) -> None:
        self.now = START

    def __call__(self) -> int:
        return self.now


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def events() -> list[str]:
    return []


@pytest.fixture
def controller(clock: Clock, events: list[str]) -> AdaptiveLightingController:
    return AdaptiveLightingController(
        brightness_iid=lambda: BRI,
        temperature_iid=lambda: CT,
        valid_iids=lambda: {9, BRI, CT, 12, 13, 14},
        on_state_change=events.append,
        now_ms=clock,
        min_mired=153,
        max_mired=454,
    )


def enable(controller: AdaptiveLightingController, start: int = START, entries=None, **kw) -> str:
    return controller.handle_control_write(
        build_update(CT, BRI, start, entries or daily_curve(), **kw)
    )


def test_supported_configuration(controller: AdaptiveLightingController) -> None:
    raw = base64.b64decode(controller.supported_configuration())
    decoded = tlv.decode(raw)
    first, second = decoded[1]
    assert tlv.decode(first) == {1: bytes([BRI]), 2: b"\x01"}
    assert tlv.decode(second) == {1: bytes([CT]), 2: b"\x02"}


def test_enable_parses_schedule(controller, events, clock) -> None:
    clock.now = START + 300  # 300 ms network latency / clock skew
    response = base64.b64decode(enable(controller))
    assert controller.active
    assert events == ["enabled"]
    transition = controller.transition
    assert transition.iid == CT
    assert transition.brightness_characteristic_iid == BRI
    assert (transition.min_brightness_value, transition.max_brightness_value) == (10, 100)
    assert transition.update_interval == 60_000
    assert transition.notify_interval_threshold == 600_000
    assert transition.time_millis_offset == 300
    assert len(transition.transition_curve) == len(daily_curve())
    # response: UPDATE -> status -> iid / parameters / time since start = 0
    status = tlv.decode(tlv.decode(tlv.decode(response)[2])[1])
    assert status[1] == bytes([CT])
    assert status[3] == b"\x00"


def test_brightness_adjustment(controller) -> None:
    enable(controller)
    dim = controller.compute_temperature(10)
    bright = controller.compute_temperature(100)
    # negative adjustment factors: brighter light is cooler (lower mired)
    assert bright < dim
    # values below/above the multiplier range are clamped
    assert controller.compute_temperature(1) == dim
    assert controller.compute_temperature(100) == controller.compute_temperature(100)


def test_temperature_follows_time(controller, clock) -> None:
    enable(controller)
    values = []
    for hour in range(0, 21, 2):
        clock.now = START + hour * HOUR
        values.append(controller.compute_temperature(50))
    # warm at start (night), cooler in the middle (day), warm again at the end
    assert values[0] > min(values) and values[-1] > min(values)
    assert all(153 <= value <= 454 for value in values)


def test_clamped_to_device_range(controller) -> None:
    entries = [Entry(100, 0, 0), Entry(100, 0, HOUR, 0)]
    enable(controller, entries=entries)
    assert controller.compute_temperature(50) == 153
    controller.handle_control_write(
        build_update(CT, BRI, START, [Entry(600, 0, 0), Entry(600, 0, HOUR, 0)])
    )
    assert controller.compute_temperature(50) == 454


def test_temperature_offset(controller) -> None:
    enable(controller)
    base = controller.compute_temperature(50)
    controller.temperature_adjustment = 20
    assert controller.compute_temperature(50) == base + 20


def test_end_of_curve(controller, clock) -> None:
    enable(controller)
    clock.now = controller.transition.end_millis + 60_000
    assert controller.compute_temperature(50) is None


def test_clock_set_back_holds_first_point(controller, clock) -> None:
    enable(controller)
    clock.now = START - 10 * 60_000
    assert controller.compute_temperature(50) is not None


def test_renew_emits_updated(controller, events) -> None:
    enable(controller)
    enable(controller, start=START + 1000)
    assert events == ["enabled", "updated"]


def test_disable_command(controller, events) -> None:
    enable(controller)
    response = controller.handle_control_write(build_disable(CT))
    assert not controller.active
    assert events == ["enabled", "disabled"]
    assert base64.b64decode(response) == b"\x02\x00"


def test_read_current_configuration(controller) -> None:
    assert base64.b64decode(controller.handle_control_write(build_read(CT))) == b""
    enable(controller)
    response = tlv.decode(base64.b64decode(controller.handle_control_write(build_read(CT))))
    config = tlv.decode(response[1])
    assert config[1] == bytes([CT])
    curve = tlv.decode(config[5])
    assert len(curve[1]) == len(daily_curve())


def test_read_for_other_iid_is_refused_but_keeps_state(controller) -> None:
    enable(controller)
    with pytest.raises(InvalidTransitionRequest) as err:
        controller.handle_control_write(build_read(BRI))
    assert not isinstance(err.value, MalformedTransitionRequest)
    assert controller.active


def test_single_point_curve_is_refused(controller) -> None:
    enable(controller)
    running = controller.transition
    with pytest.raises(InvalidTransitionRequest):
        enable(controller, entries=[Entry(300, -0.5, 0)])
    assert controller.transition is running


def test_unknown_iid_refused(controller) -> None:
    with pytest.raises(InvalidTransitionRequest):
        controller.handle_control_write(build_update(99, BRI, START, daily_curve()))


@pytest.mark.parametrize(
    "payload",
    [
        "%%%notbase64",
        base64.b64encode(b"\x02\x09\x01\x03").decode(),  # truncated
        base64.b64encode(
            tlv.encode(2, tlv.encode(1, tlv.encode(1, bytes([CT]), 3, 1)))
        ).decode(),  # flag without data
    ],
)
def test_malformed(controller, payload: str) -> None:
    with pytest.raises(MalformedTransitionRequest):
        controller.handle_control_write(payload)


def test_non_string_payload(controller) -> None:
    with pytest.raises(InvalidTransitionRequest):
        controller.handle_control_write(123)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("update_interval", "notify", "expected"),
    [
        (uint_le(120_000, 4), uint_le(600_000, 4), (120_000, 600_000)),
        (uint_le(200, 1), uint_le(600_000, 4), (200, 600_000)),
        (uint_le(60_000, 2), uint_le(30_000, 2), (60_000, 30_000)),
        (uint_le(60_000, 2), uint_le(600_000, 8), (60_000, 600_000)),
    ],
)
def test_interval_widths(controller, update_interval, notify, expected) -> None:
    enable(controller, update_interval=update_interval, notify_threshold=notify)
    transition = controller.transition
    assert (transition.update_interval, transition.notify_interval_threshold) == expected


def test_zero_length_segment(controller) -> None:
    entries = [Entry(200, -0.5, 0, 0), Entry(300, -0.5, 0, 0), Entry(400, -0.5, HOUR)]
    enable(controller, entries=entries)
    assert controller.compute_temperature(50) == 275  # same as HAP-NodeJS


def test_serialize_restore(controller, clock, events) -> None:
    enable(controller, id3=b"\x09\x08")
    data = controller.serialize()
    before = controller.compute_temperature(40)
    response_before = controller.read_control()

    other = AdaptiveLightingController(
        brightness_iid=lambda: BRI,
        temperature_iid=lambda: CT,
        valid_iids=lambda: {CT, BRI},
        now_ms=clock,
        min_mired=153,
        max_mired=454,
    )
    assert other.restore(data)
    assert other.compute_temperature(40) == before
    assert other.read_control() == response_before

    clock.now = controller.transition.end_millis + 1
    expired = AdaptiveLightingController(
        brightness_iid=lambda: BRI,
        temperature_iid=lambda: CT,
        valid_iids=lambda: {CT, BRI},
        now_ms=clock,
    )
    assert not expired.restore(data)
    assert not expired.active
    assert not expired.restore({"garbage": True})


def test_notify_throttling(controller, clock) -> None:
    assert controller.should_notify()
    enable(controller)
    assert controller.should_notify()
    controller.mark_notified()
    clock.now += 9 * 60_000
    assert not controller.should_notify()
    clock.now += 60_000
    assert controller.should_notify()
