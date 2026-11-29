"""Builders for HomeKit Adaptive Lighting control point payloads.

These mirror what an Apple controller (iPhone / home hub) writes to the
``CharacteristicValueTransitionControl`` characteristic, using the same layout
as the HAP-NodeJS test-suite.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass
import os

from custom_components.adaptive_homekit import tlv
from custom_components.adaptive_homekit.adaptive_lighting import EPOCH_2001_MS

HOUR = 3_600_000


@dataclass
class Entry:
    """A transition curve point as sent by the controller."""

    temperature: float
    adjustment_factor: float
    transition_offset: int
    duration: int | None = None


def daily_curve() -> list[Entry]:
    """A realistic 24h curve: warm at night, cool around noon."""
    temps = [400, 370, 330, 280, 230, 200, 180, 170, 175, 190, 220, 260, 310, 360, 400]
    factors = [
        -0.4,
        -0.45,
        -0.5,
        -0.55,
        -0.6,
        -0.65,
        -0.7,
        -0.7,
        -0.7,
        -0.65,
        -0.6,
        -0.55,
        -0.5,
        -0.45,
        -0.4,
    ]
    entries = []
    for index, (temp, factor) in enumerate(zip(temps, factors, strict=True)):
        entries.append(
            Entry(
                temperature=float(temp),
                adjustment_factor=factor,
                transition_offset=0 if index == 0 else int(1.5 * HOUR),
                duration=None if index == 0 else (15 * 60_000 if index % 3 == 0 else 0),
            )
        )
    return entries


def uint_le(value: int, width: int) -> bytes:
    """Fixed width little endian unsigned int."""
    return value.to_bytes(width, "little")


def build_update(
    temperature_iid: int,
    brightness_iid: int,
    start_millis: int,
    entries: list[Entry],
    update_interval: bytes | None = None,
    notify_threshold: bytes | None = None,
    transition_id: bytes | None = None,
    id3: bytes | None = None,
    multiplier_range: tuple[int, int] = (10, 100),
) -> str:
    """Build the base64 'enable / renew Adaptive Lighting' write."""
    start = uint_le(start_millis - EPOCH_2001_MS, 8)
    params = tlv.encode(0x01, transition_id or bytes([0xAB] * 16), 0x02, start)
    if id3 is not None:
        params += tlv.encode(0x03, id3)
    raw_entries = []
    for entry in entries:
        data = tlv.encode(
            0x01,
            tlv.write_float32(entry.adjustment_factor),
            0x02,
            tlv.write_float32(entry.temperature),
            0x03,
            tlv.write_uint_le(entry.transition_offset),
        )
        if entry.duration is not None:
            data += tlv.encode(0x04, tlv.write_uint_le(entry.duration))
        raw_entries.append(data)
    curve = tlv.encode(
        0x01,
        raw_entries,
        0x02,
        tlv.write_uint_le(brightness_iid),
        0x03,
        tlv.encode(
            0x01,
            tlv.write_uint32(multiplier_range[0]),
            0x02,
            tlv.write_uint32(multiplier_range[1]),
        ),
    )
    configuration = tlv.encode(
        0x01,
        tlv.write_uint_le(temperature_iid),
        0x02,
        params,
        0x03,
        1,
        0x05,
        curve,
        0x06,
        update_interval if update_interval is not None else uint_le(60_000, 2),
        0x08,
        notify_threshold if notify_threshold is not None else uint_le(600_000, 4),
    )
    return base64.b64encode(tlv.encode(0x02, tlv.encode(0x01, configuration))).decode()


def build_disable(temperature_iid: int) -> str:
    """Build the 'turn Adaptive Lighting off' write (only the iid)."""
    return base64.b64encode(
        tlv.encode(0x02, tlv.encode(0x01, tlv.encode(0x01, tlv.write_uint_le(temperature_iid))))
    ).decode()


def build_read(iid: int) -> str:
    """Build a 'read current transition configuration' write."""
    return base64.b64encode(tlv.encode(0x01, tlv.encode(0x01, tlv.write_uint_le(iid)))).decode()


def random_transition_id() -> bytes:
    """16 random bytes."""
    return os.urandom(16)
