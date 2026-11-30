# SPDX-License-Identifier: GPL-3.0-or-later
"""TLV8 helpers used by the HomeKit Adaptive Lighting protocol.

HAP-python ships a TLV8 decoder, but it concatenates repeated tags and cannot
decode *lists* of items separated by the ``0x00 0x00`` delimiter, which the
transition curve of Adaptive Lighting relies on. This module provides a small,
dependency-free implementation that mirrors HAP-NodeJS' ``tlv.ts`` semantics.
"""

from __future__ import annotations

from collections.abc import Iterable
import struct

DELIMITER = b"\x00\x00"

TLVValue = bytes | int | list[bytes]


def _item(tag: int, data: bytes) -> bytes:
    """Encode a single item, splitting values longer than 255 bytes."""
    if len(data) <= 255:
        return bytes((tag, len(data))) + data
    out = bytearray()
    for start in range(0, len(data), 255):
        chunk = data[start : start + 255]
        out += bytes((tag, len(chunk))) + chunk
    return bytes(out)


def encode(*args: int | TLVValue) -> bytes:
    """Encode ``tag, value, tag, value, ...`` into TLV8.

    A value can be ``bytes``, a single-byte ``int`` or a ``list`` of ``bytes``;
    list entries are encoded with the same tag and separated by delimiters.
    """
    if len(args) % 2:
        raise ValueError("encode() expects tag/value pairs")
    out = bytearray()
    for index in range(0, len(args), 2):
        tag = args[index]
        value = args[index + 1]
        if not isinstance(tag, int):
            raise TypeError("TLV tags must be integers")
        if isinstance(value, int):
            out += _item(tag, bytes((value,)))
        elif isinstance(value, list):
            if not value:
                out += bytes((tag, 0))
            for position, entry in enumerate(value):
                if position:
                    out += DELIMITER
                out += _item(tag, entry)
        else:
            out += _item(tag, bytes(value))
    return bytes(out)


def decode(data: bytes) -> dict[int, bytes | list[bytes]]:
    """Decode TLV8 data, reassembling fragments and collecting lists.

    Items with the same tag that follow a delimiter become a ``list``;
    consecutive fragments (previous length 255) are concatenated.
    """
    result: dict[int, bytes | list[bytes]] = {}
    index = 0
    last_tag = -1
    last_length = -1
    after_delimiter = False
    while index < len(data):
        if index + 2 > len(data):
            raise ValueError(f"Truncated TLV header at offset {index}")
        tag = data[index]
        length = data[index + 1]
        index += 2
        if index + length > len(data):
            raise ValueError(f"Truncated TLV value at offset {index - 2}")
        value = data[index : index + length]
        index += length

        if tag == 0 and length == 0:
            after_delimiter = True
            continue

        existing = result.get(tag)
        if existing is None:
            result[tag] = value
        elif after_delimiter and last_tag == tag:
            if isinstance(existing, list):
                existing.append(value)
            else:
                result[tag] = [existing, value]
        elif last_tag == tag and last_length == 255:
            if isinstance(existing, list):
                existing[-1] = existing[-1] + value
            else:
                result[tag] = existing + value
        else:
            raise ValueError(f"Duplicated TLV entry with tag {tag}")

        last_tag = tag
        last_length = length
        after_delimiter = False
    return result


def get_bytes(tlv: dict[int, bytes | list[bytes]], tag: int) -> bytes | None:
    """Return a single (non list) value for ``tag``."""
    value = tlv.get(tag)
    if isinstance(value, list):
        return value[0] if value else None
    return value


def get_list(tlv: dict[int, bytes | list[bytes]], tag: int) -> list[bytes]:
    """Return ``tag`` as a list, whether it was encoded once or many times."""
    value = tlv.get(tag)
    if value is None:
        return []
    if isinstance(value, list):
        return value
    return [value]


def read_uint_le(data: bytes) -> int:
    """Read a variable sized (1, 2, 4 or 8 bytes) little endian unsigned int."""
    if len(data) not in (1, 2, 4, 8):
        raise ValueError(f"Cannot read uint with length {len(data)}")
    return int.from_bytes(data, "little")


def write_uint_le(value: int) -> bytes:
    """Write ``value`` using the smallest of 1, 2, 4 or 8 bytes (little endian)."""
    if value < 0:
        raise ValueError("Cannot encode a negative unsigned integer")
    for size in (1, 2, 4, 8):
        if value < 1 << (8 * size):
            return value.to_bytes(size, "little")
    raise ValueError("Integer too large")


def write_uint32(value: int) -> bytes:
    """Write a 32 bit little endian unsigned int."""
    return struct.pack("<I", value)


def write_float32(value: float) -> bytes:
    """Write a 32 bit little endian float."""
    return struct.pack("<f", value)


def read_float32(data: bytes) -> float:
    """Read a 32 bit little endian float."""
    return struct.unpack("<f", data[:4])[0]


def concat(parts: Iterable[bytes]) -> bytes:
    """Concatenate encoded TLV parts."""
    return b"".join(parts)
