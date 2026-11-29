"""TLV8 encoding/decoding."""

import pytest

from custom_components.adaptive_homekit import tlv


def test_roundtrip_simple() -> None:
    data = tlv.encode(1, b"\x01\x02", 2, 7)
    assert data == b"\x01\x02\x01\x02\x02\x01\x07"
    assert tlv.decode(data) == {1: b"\x01\x02", 2: b"\x07"}


def test_list_with_delimiters() -> None:
    data = tlv.encode(1, [b"a", b"bb", b"ccc"], 2, b"x")
    assert data == b"\x01\x01a\x00\x00\x01\x02bb\x00\x00\x01\x03ccc\x02\x01x"
    decoded = tlv.decode(data)
    assert decoded[1] == [b"a", b"bb", b"ccc"]
    assert tlv.get_list(decoded, 2) == [b"x"]
    assert tlv.get_bytes(decoded, 1) == b"a"


def test_fragmentation_over_255_bytes() -> None:
    value = bytes(range(256)) * 2  # 512 bytes
    data = tlv.encode(5, value)
    assert data[:2] == b"\x05\xff"
    assert tlv.decode(data) == {5: value}


def test_empty_list_and_empty_value() -> None:
    assert tlv.encode(1, []) == b"\x01\x00"
    assert tlv.decode(b"\x02\x00") == {2: b""}


@pytest.mark.parametrize("data", [b"\x01", b"\x01\x05abc"])
def test_truncated(data: bytes) -> None:
    with pytest.raises(ValueError):
        tlv.decode(data)


def test_duplicate_without_delimiter_rejected() -> None:
    with pytest.raises(ValueError):
        tlv.decode(b"\x01\x01a\x01\x01b")


@pytest.mark.parametrize(
    ("value", "encoded"),
    [(0, b"\x00"), (255, b"\xff"), (256, b"\x00\x01"), (70000, b"\x70\x11\x01\x00")],
)
def test_variable_uint(value: int, encoded: bytes) -> None:
    assert tlv.write_uint_le(value) == encoded
    assert tlv.read_uint_le(encoded) == value


def test_float_roundtrip() -> None:
    assert tlv.read_float32(tlv.write_float32(-0.5)) == -0.5
