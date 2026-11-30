# SPDX-License-Identifier: GPL-3.0-or-later
# Derived from HAP-NodeJS (Apache-2.0, see NOTICE and LICENSES/Apache-2.0.txt).
"""HomeKit Adaptive Lighting protocol (characteristic value transitions).

Apple does not publish this part of the HomeKit Accessory Protocol. This module
is a faithful Python port of the reverse engineered implementation shipped in
HAP-NodeJS (``src/lib/controller/AdaptiveLightingController.ts``) which is used
by Homebridge and is known to make the *Adaptive Lighting* toggle appear in the
Apple Home app. The wire format produced here is verified byte-for-byte against
HAP-NodeJS by the test-suite (``tests/test_hap_nodejs_parity.py``).

How it works
------------
A Lightbulb service that exposes ``Brightness`` and ``ColorTemperature`` plus
the three characteristics below is considered Adaptive Lighting capable:

* ``SupportedCharacteristicValueTransitionConfiguration`` (0x144, read): tells
  the controller which characteristic iids support which transition type.
* ``CharacteristicValueTransitionControl`` (0x143, read/write with response):
  the control point. The Home app (or a home hub, every ~24h) writes a
  *transition curve* (temperature + brightness adjustment factor over time).
* ``CharacteristicValueActiveTransitionCount`` (0x24B, read/notify): number of
  active transitions (0 or 1), used by the Home app to show the toggle state.

The accessory itself must then periodically (``update_interval``, usually 60 s)
compute the colour temperature for the current time *and brightness*, apply it
to the light and only send event notifications every
``notify_interval_threshold`` (usually 10 min).

This module is intentionally independent from Home Assistant and HAP-python so
it can be unit tested in isolation.
"""

from __future__ import annotations

import base64
import binascii
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
import logging
import math
import struct
import time
from typing import Any

from . import tlv

_LOGGER = logging.getLogger(__name__)

# Milliseconds between the unix epoch and 2001-01-01T00:00:00Z (Apple epoch).
EPOCH_2001_MS = 978_307_200_000

DEFAULT_UPDATE_INTERVAL_MS = 60_000
DEFAULT_MIN_MIRED = 140
DEFAULT_MAX_MIRED = 500


class _Supported:
    """SupportedCharacteristicValueTransitionConfiguration TLV types."""

    SUPPORTED_TRANSITION_CONFIGURATION = 0x01
    CHARACTERISTIC_IID = 0x01
    TRANSITION_TYPE = 0x02
    TYPE_BRIGHTNESS = 0x01
    TYPE_COLOR_TEMPERATURE = 0x02


class _Control:
    """CharacteristicValueTransitionControl TLV types."""

    READ_CURRENT_VALUE_TRANSITION_CONFIGURATION = 0x01
    UPDATE_VALUE_TRANSITION_CONFIGURATION = 0x02


class _Config:
    """ValueTransitionConfiguration TLV types."""

    VALUE_TRANSITION_CONFIGURATION = 0x01  # inside UPDATE
    CHARACTERISTIC_IID = 0x01
    TRANSITION_PARAMETERS = 0x02
    UNKNOWN_3 = 0x03  # always 1 when enabling; missing when disabling
    TRANSITION_CURVE_CONFIGURATION = 0x05
    UPDATE_INTERVAL = 0x06
    NOTIFY_INTERVAL_THRESHOLD = 0x08


class _Params:
    """ValueTransitionParameters TLV types."""

    TRANSITION_ID = 0x01
    START_TIME = 0x02
    UNKNOWN_3 = 0x03


class _Curve:
    """TransitionCurveConfiguration TLV types."""

    TRANSITION_ENTRY = 0x01
    ADJUSTMENT_CHARACTERISTIC_IID = 0x02
    ADJUSTMENT_MULTIPLIER_RANGE = 0x03
    # entry
    ADJUSTMENT_FACTOR = 0x01
    VALUE = 0x02
    TRANSITION_OFFSET = 0x03
    DURATION = 0x04
    # multiplier range
    MIN_MULTIPLIER = 0x01
    MAX_MULTIPLIER = 0x02


class _Status:
    """ValueTransitionConfigurationResponse / Status TLV types."""

    VALUE_CONFIGURATION_STATUS = 0x01
    CHARACTERISTIC_IID = 0x01
    TRANSITION_PARAMETERS = 0x02
    TIME_SINCE_START = 0x03


class InvalidTransitionRequest(Exception):
    """The controller sent a request we refuse; the running state is kept.

    Maps to HAP status -70410 (INVALID_VALUE_IN_REQUEST).
    """


class MalformedTransitionRequest(InvalidTransitionRequest):
    """The request could not be parsed; Adaptive Lighting must be disabled.

    Maps to HAP status -70402 (SERVICE_COMMUNICATION_FAILURE), like HAP-NodeJS.
    """


@dataclass(slots=True)
class TransitionCurveEntry:
    """One point of the transition curve sent by the HomeKit controller.

    ``duration`` follows HAP-NodeJS' storage convention: it is the ``DURATION``
    value of the *next* TLV entry, i.e. how long this point is held before the
    interpolation towards the next point starts.
    """

    temperature: float
    brightness_adjustment_factor: float
    transition_time: int
    duration: int | None = None


@dataclass(slots=True)
class ActiveTransition:
    """State of an active Adaptive Lighting transition (persisted to disk)."""

    iid: int
    transition_start_millis: int
    time_millis_offset: int
    transition_id: str  # 16 bytes, hex
    transition_start_buffer: str  # 8 bytes, hex
    id3: str | None
    brightness_characteristic_iid: int
    min_brightness_value: int
    max_brightness_value: int
    transition_curve: list[TransitionCurveEntry] = field(default_factory=list)
    update_interval: int = DEFAULT_UPDATE_INTERVAL_MS
    notify_interval_threshold: int = 600_000

    def as_dict(self) -> dict[str, Any]:
        """Serialize to a JSON compatible dict."""
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ActiveTransition:
        """Deserialize from :meth:`as_dict` output."""
        data = dict(data)
        curve = [TransitionCurveEntry(**entry) for entry in data.pop("transition_curve")]
        return cls(transition_curve=curve, **data)

    @property
    def end_millis(self) -> int:
        """Unix time (controller clock) at which the curve ends."""
        total = 0
        for entry in self.transition_curve:
            total += entry.transition_time + (entry.duration or 0)
        return self.transition_start_millis + total


@dataclass(slots=True)
class TransitionPoint:
    """Result of evaluating the curve for a given time."""

    temperature: float
    adjustment_factor: float
    curve_index: int


def js_round(value: float) -> int:
    """Round like JavaScript's ``Math.round`` (half up), not banker's rounding."""
    return math.floor(value + 0.5)


def _b64decode(value: str) -> bytes:
    try:
        return base64.b64decode(value, validate=False)
    except (binascii.Error, ValueError) as err:
        raise MalformedTransitionRequest("Invalid base64 payload") from err


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _uint(data: bytes | None) -> int:
    if not data:
        raise MalformedTransitionRequest("Missing integer value")
    return int.from_bytes(data, "little")


class AdaptiveLightingController:
    """Implements the HomeKit side of Adaptive Lighting for one Lightbulb.

    :param brightness_iid: callable returning the Brightness characteristic iid.
    :param temperature_iid: callable returning the ColorTemperature iid.
    :param valid_iids: callable returning every iid of the Lightbulb service.
    :param on_state_change: called with ``"enabled"``, ``"updated"``,
        ``"disabled"`` whenever the transition changes (for persistence and
        for updating ``CharacteristicValueActiveTransitionCount``).
    :param now_ms: clock source (injectable for tests).
    """

    def __init__(
        self,
        brightness_iid: Callable[[], int],
        temperature_iid: Callable[[], int],
        valid_iids: Callable[[], set[int]],
        on_state_change: Callable[[str], None] | None = None,
        now_ms: Callable[[], int] | None = None,
        min_mired: int = DEFAULT_MIN_MIRED,
        max_mired: int = DEFAULT_MAX_MIRED,
        temperature_adjustment: int = 0,
    ) -> None:
        self._brightness_iid = brightness_iid
        self._temperature_iid = temperature_iid
        self._valid_iids = valid_iids
        self._on_state_change = on_state_change
        self._now_ms = now_ms or (lambda: int(time.time() * 1000))
        self.min_mired = min_mired
        self.max_mired = max_mired
        self.temperature_adjustment = temperature_adjustment
        self.transition: ActiveTransition | None = None
        self.last_notification_ms = 0

    # ------------------------------------------------------------------ state

    @property
    def active(self) -> bool:
        """Return True when Adaptive Lighting is enabled."""
        return self.transition is not None

    def now(self) -> int:
        """Current time in unix epoch milliseconds."""
        return self._now_ms()

    def disable(self, reason: str = "manual") -> bool:
        """Disable Adaptive Lighting. Returns True if it was active."""
        if self.transition is None:
            return False
        _LOGGER.debug("Disabling adaptive lighting (%s)", reason)
        self.transition = None
        self.last_notification_ms = 0
        self._emit("disabled")
        return True

    def restore(self, data: dict[str, Any]) -> bool:
        """Restore a persisted transition. Returns False if expired/invalid."""
        try:
            transition = ActiveTransition.from_dict(data)
        except TypeError, KeyError, ValueError:
            _LOGGER.warning("Ignoring invalid persisted adaptive lighting state")
            return False
        self.transition = transition
        if self.current_point() is None:
            _LOGGER.debug("Persisted adaptive lighting schedule has expired")
            self.transition = None
            return False
        return True

    def serialize(self) -> dict[str, Any] | None:
        """Return the persisted representation of the active transition."""
        return self.transition.as_dict() if self.transition else None

    def _emit(self, event: str) -> None:
        if self._on_state_change is not None:
            self._on_state_change(event)

    # ------------------------------------------------------ HAP characteristic

    def supported_configuration(self) -> str:
        """Value of SupportedCharacteristicValueTransitionConfiguration."""
        brightness = tlv.encode(
            _Supported.CHARACTERISTIC_IID,
            tlv.write_uint_le(self._brightness_iid()),
            _Supported.TRANSITION_TYPE,
            _Supported.TYPE_BRIGHTNESS,
        )
        temperature = tlv.encode(
            _Supported.CHARACTERISTIC_IID,
            tlv.write_uint_le(self._temperature_iid()),
            _Supported.TRANSITION_TYPE,
            _Supported.TYPE_COLOR_TEMPERATURE,
        )
        return _b64(
            tlv.encode(_Supported.SUPPORTED_TRANSITION_CONFIGURATION, [brightness, temperature])
        )

    def read_control(self) -> str:
        """Value returned on a read of CharacteristicValueTransitionControl."""
        return _b64(self._status_response())

    def handle_control_write(self, value: str) -> str:
        """Handle a write to CharacteristicValueTransitionControl.

        Returns the base64 encoded write response.
        """
        if not isinstance(value, str):
            raise InvalidTransitionRequest("TransitionControl expects a tlv8 string")
        try:
            data = tlv.decode(_b64decode(value))
        except ValueError as err:
            raise MalformedTransitionRequest(str(err)) from err

        responses: list[bytes] = []
        read = tlv.get_bytes(data, _Control.READ_CURRENT_VALUE_TRANSITION_CONFIGURATION)
        if read is not None:
            response = self._handle_read(read)
            if response:
                responses.append(response)
        update = tlv.get_bytes(data, _Control.UPDATE_VALUE_TRANSITION_CONFIGURATION)
        if update is not None:
            responses.append(self._handle_update(update))
        return _b64(b"".join(responses))

    # ------------------------------------------------------------- internals

    def _parameters(self) -> bytes:
        assert self.transition is not None
        active = self.transition
        params = tlv.encode(
            _Params.TRANSITION_ID,
            bytes.fromhex(active.transition_id),
            _Params.START_TIME,
            bytes.fromhex(active.transition_start_buffer),
        )
        if active.id3:
            params += tlv.encode(_Params.UNKNOWN_3, bytes.fromhex(active.id3))
        return params

    def _status_response(self, time_since_start: int | None = None) -> bytes:
        if self.transition is None:
            return b""
        active = self.transition
        if time_since_start is None:
            time_since_start = (
                self.now() - active.time_millis_offset - active.transition_start_millis
            )
        status = tlv.encode(
            _Status.CHARACTERISTIC_IID,
            tlv.write_uint_le(active.iid),
            _Status.TRANSITION_PARAMETERS,
            self._parameters(),
            _Status.TIME_SINCE_START,
            tlv.write_uint_le(max(0, int(time_since_start))),
        )
        return tlv.encode(_Status.VALUE_CONFIGURATION_STATUS, status)

    def _handle_read(self, buffer: bytes) -> bytes | None:
        request = tlv.decode(buffer)
        iid = _uint(tlv.get_bytes(request, _Config.CHARACTERISTIC_IID))
        if self.transition is None:
            return None
        active = self.transition
        if active.iid != iid:
            _LOGGER.warning(
                "Adaptive lighting iid mismatch (active %s, requested %s)",
                active.iid,
                iid,
            )
            raise InvalidTransitionRequest("iid mismatch")

        curve = active.transition_curve
        entries = []
        for index, entry in enumerate(curve):
            duration = (curve[index - 1].duration or 0) if index > 0 else 0
            entries.append(
                tlv.encode(
                    _Curve.ADJUSTMENT_FACTOR,
                    tlv.write_float32(entry.brightness_adjustment_factor),
                    _Curve.VALUE,
                    tlv.write_float32(entry.temperature),
                    _Curve.TRANSITION_OFFSET,
                    tlv.write_uint_le(entry.transition_time),
                    _Curve.DURATION,
                    tlv.write_uint_le(duration),
                )
            )
        curve_config = tlv.encode(
            _Curve.TRANSITION_ENTRY,
            entries,
            _Curve.ADJUSTMENT_CHARACTERISTIC_IID,
            tlv.write_uint_le(active.brightness_characteristic_iid),
            _Curve.ADJUSTMENT_MULTIPLIER_RANGE,
            tlv.encode(
                _Curve.MIN_MULTIPLIER,
                tlv.write_uint32(active.min_brightness_value),
                _Curve.MAX_MULTIPLIER,
                tlv.write_uint32(active.max_brightness_value),
            ),
        )
        return tlv.encode(
            _Control.READ_CURRENT_VALUE_TRANSITION_CONFIGURATION,
            tlv.encode(
                _Config.CHARACTERISTIC_IID,
                tlv.write_uint_le(active.iid),
                _Config.TRANSITION_PARAMETERS,
                self._parameters(),
                _Config.UNKNOWN_3,
                1,
                _Config.TRANSITION_CURVE_CONFIGURATION,
                curve_config,
                _Config.UPDATE_INTERVAL,
                tlv.write_uint_le(active.update_interval),
                _Config.NOTIFY_INTERVAL_THRESHOLD,
                tlv.write_uint_le(active.notify_interval_threshold),
            ),
        )

    def _handle_update(self, buffer: bytes) -> bytes:
        try:
            return self._parse_update(buffer)
        except MalformedTransitionRequest:
            raise
        except InvalidTransitionRequest:
            raise
        except (ValueError, IndexError, struct.error) as err:
            raise MalformedTransitionRequest(str(err)) from err

    def _parse_update(self, buffer: bytes) -> bytes:
        update = tlv.decode(buffer)
        config_raw = tlv.get_bytes(update, _Config.VALUE_TRANSITION_CONFIGURATION)
        if config_raw is None:
            raise MalformedTransitionRequest("Missing value transition configuration")
        config = tlv.decode(config_raw)
        iid = _uint(tlv.get_bytes(config, _Config.CHARACTERISTIC_IID))
        if iid not in self._valid_iids():
            raise InvalidTransitionRequest(f"Unknown characteristic iid {iid}")

        param3 = tlv.get_bytes(config, _Config.UNKNOWN_3)
        if not param3 or param3[0] == 0:
            # The controller only sent the iid: Adaptive Lighting is turned off.
            self.disable("homekit")
            return tlv.encode(_Control.UPDATE_VALUE_TRANSITION_CONFIGURATION, b"")

        params_raw = tlv.get_bytes(config, _Config.TRANSITION_PARAMETERS)
        curve_raw = tlv.get_bytes(config, _Config.TRANSITION_CURVE_CONFIGURATION)
        notify_raw = tlv.get_bytes(config, _Config.NOTIFY_INTERVAL_THRESHOLD)
        if params_raw is None or curve_raw is None or notify_raw is None:
            raise MalformedTransitionRequest("Incomplete transition configuration")
        params = tlv.decode(params_raw)
        curve_config = tlv.decode(curve_raw)

        update_interval_raw = tlv.get_bytes(config, _Config.UPDATE_INTERVAL)
        update_interval = (
            _uint(update_interval_raw) if update_interval_raw else DEFAULT_UPDATE_INTERVAL_MS
        )
        notify_interval = _uint(notify_raw)

        transition_id = tlv.get_bytes(params, _Params.TRANSITION_ID)
        start_time = tlv.get_bytes(params, _Params.START_TIME)
        id3 = tlv.get_bytes(params, _Params.UNKNOWN_3)
        if transition_id is None or start_time is None or len(start_time) != 8:
            raise MalformedTransitionRequest("Invalid transition parameters")
        start_millis = EPOCH_2001_MS + int.from_bytes(start_time, "little")
        time_offset = self.now() - start_millis

        curve: list[TransitionCurveEntry] = []
        previous: TransitionCurveEntry | None = None
        for raw_entry in tlv.get_list(curve_config, _Curve.TRANSITION_ENTRY):
            entry = tlv.decode(raw_entry)
            factor = tlv.get_bytes(entry, _Curve.ADJUSTMENT_FACTOR)
            value = tlv.get_bytes(entry, _Curve.VALUE)
            offset = tlv.get_bytes(entry, _Curve.TRANSITION_OFFSET)
            if factor is None or value is None or offset is None:
                raise MalformedTransitionRequest("Invalid transition curve entry")
            duration_raw = tlv.get_bytes(entry, _Curve.DURATION)
            duration = _uint(duration_raw) if duration_raw else None
            if previous is not None:
                previous.duration = duration
            previous = TransitionCurveEntry(
                temperature=tlv.read_float32(value),
                brightness_adjustment_factor=tlv.read_float32(factor),
                transition_time=_uint(offset),
            )
            curve.append(previous)
        if len(curve) < 2:
            raise InvalidTransitionRequest("Transition curve needs at least 2 points")

        adjustment_iid = _uint(tlv.get_bytes(curve_config, _Curve.ADJUSTMENT_CHARACTERISTIC_IID))
        range_raw = tlv.get_bytes(curve_config, _Curve.ADJUSTMENT_MULTIPLIER_RANGE)
        if range_raw is None:
            raise MalformedTransitionRequest("Missing adjustment multiplier range")
        multiplier_range = tlv.decode(range_raw)

        was_active = self.transition is not None
        self.transition = ActiveTransition(
            iid=iid,
            transition_start_millis=start_millis,
            time_millis_offset=time_offset,
            transition_id=transition_id.hex(),
            transition_start_buffer=start_time.hex(),
            id3=id3.hex() if id3 else None,
            brightness_characteristic_iid=adjustment_iid,
            min_brightness_value=_uint(tlv.get_bytes(multiplier_range, _Curve.MIN_MULTIPLIER)),
            max_brightness_value=_uint(tlv.get_bytes(multiplier_range, _Curve.MAX_MULTIPLIER)),
            transition_curve=curve,
            update_interval=update_interval or DEFAULT_UPDATE_INTERVAL_MS,
            notify_interval_threshold=notify_interval,
        )
        # Force an immediate notification for the new schedule.
        self.last_notification_ms = 0
        _LOGGER.debug(
            "Adaptive lighting %s (%d curve points, update every %d ms)",
            "renewed" if was_active else "enabled",
            len(curve),
            self.transition.update_interval,
        )
        self._emit("updated" if was_active else "enabled")
        return tlv.encode(_Control.UPDATE_VALUE_TRANSITION_CONFIGURATION, self._status_response(0))

    # ------------------------------------------------------------ evaluation

    def current_point(self, now_ms: int | None = None) -> TransitionPoint | None:
        """Evaluate the transition curve, ``None`` once the curve has ended."""
        if self.transition is None:
            return None
        active = self.transition
        now = self.now() if now_ms is None else now_ms
        offset = max(0, now - active.time_millis_offset - active.transition_start_millis)
        curve = active.transition_curve

        lower_offset = 0
        for index in range(len(curve) - 1):
            lower = curve[index]
            upper = curve[index + 1]
            lower_duration = lower.duration or 0
            lower_offset += lower.transition_time
            if lower_offset <= offset <= lower_offset + lower_duration + upper.transition_time:
                transition_offset = offset - lower_offset
                if lower.duration and transition_offset <= lower.duration:
                    return TransitionPoint(
                        lower.temperature, lower.brightness_adjustment_factor, index
                    )
                if upper.transition_time:
                    pct = (transition_offset - lower_duration) / upper.transition_time
                else:
                    pct = 1.0
                return TransitionPoint(
                    lower.temperature + (upper.temperature - lower.temperature) * pct,
                    lower.brightness_adjustment_factor
                    + (upper.brightness_adjustment_factor - lower.brightness_adjustment_factor)
                    * pct,
                    index,
                )
            if offset < lower_offset:
                # Before the first point (clock skew): hold the first value.
                return TransitionPoint(lower.temperature, lower.brightness_adjustment_factor, index)
            lower_offset += lower_duration
        return None

    def compute_temperature(self, brightness: float, now_ms: int | None = None) -> int | None:
        """Colour temperature (mired) for ``brightness`` (0-100) at ``now_ms``.

        Returns ``None`` when no transition is active or the curve has ended.
        """
        point = self.current_point(now_ms)
        if point is None or self.transition is None:
            return None
        active = self.transition
        multiplier = max(
            active.min_brightness_value,
            min(active.max_brightness_value, brightness),
        )
        temperature = js_round(point.temperature + point.adjustment_factor * multiplier)
        temperature += self.temperature_adjustment
        return max(self.min_mired, min(self.max_mired, temperature))

    def should_notify(self, now_ms: int | None = None) -> bool:
        """Return True when an event notification may be sent to controllers."""
        if self.transition is None:
            return True
        now = self.now() if now_ms is None else now_ms
        return now - self.last_notification_ms >= self.transition.notify_interval_threshold

    def mark_notified(self, now_ms: int | None = None) -> None:
        """Record that event notifications have just been sent."""
        self.last_notification_ms = self.now() if now_ms is None else now_ms

    @property
    def update_interval_seconds(self) -> float:
        """Interval at which the light must be updated."""
        if self.transition is None:
            return DEFAULT_UPDATE_INTERVAL_MS / 1000
        return max(1.0, self.transition.update_interval / 1000)
