"""Brightness curve: interpolation, midnight, daylight saving time, parsing."""

from __future__ import annotations

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from custom_components.adaptive_homekit.brightness_curve import (
    DEFAULT_CURVE_CONFIG,
    BrightnessCurve,
    CurveError,
    CurvePoint,
)

PARIS = ZoneInfo("Europe/Paris")


def at(hour: int, minute: int = 0, second: int = 0) -> float:
    return hour * 60 + minute + second / 60


@pytest.fixture
def curve() -> BrightnessCurve:
    return BrightnessCurve.default()


@pytest.mark.parametrize(
    ("time", "expected"),
    [
        ((0, 0), 5),
        ((2, 0), 5),
        ((5, 0), 10),
        ((6, 0), 30),
        ((8, 0), 75),
        ((12, 0), 100),
        ((15, 0), 90),
        ((17, 0), 70),
        ((20, 0), 40),
        ((22, 0), 20),
        ((23, 0), 10),
    ],
)
def test_exact_points(curve: BrightnessCurve, time, expected) -> None:
    assert curve.value_at_minute(at(*time)) == expected


def test_linear_interpolation(curve: BrightnessCurve) -> None:
    assert curve.value_at_minute(at(7, 0)) == pytest.approx(52.5)  # 30 → 75 over 2h
    assert curve.value_at_minute(at(18, 30)) == pytest.approx(55)  # 70 → 40 over 3h
    assert curve.value_at_minute(at(5, 30)) == pytest.approx(20)
    assert curve.value_at_minute(at(13, 30)) == pytest.approx(95)


def test_wraps_past_midnight() -> None:
    curve = BrightnessCurve.parse("06:00 60\n22:00 20")
    # 22:00 (20 %) → next day 06:00 (60 %): 8 h, +5 % per hour
    assert curve.value_at_minute(at(22)) == 20
    assert curve.value_at_minute(at(23, 59, 59)) == pytest.approx(30, abs=0.01)
    assert curve.value_at_minute(at(0)) == pytest.approx(30)
    assert curve.value_at_minute(at(2)) == pytest.approx(40)
    assert curve.value_at_minute(at(6)) == 60
    # continuity at midnight
    assert curve.value_at_minute(1440 - 1e-6) == pytest.approx(curve.value_at_minute(0))


def test_default_curve_continuous_at_midnight(curve: BrightnessCurve) -> None:
    # 23:00 → 10 %, 00:00 → 5 %
    assert curve.value_at_minute(at(23, 30)) == pytest.approx(7.5)


def test_single_point_is_constant() -> None:
    curve = BrightnessCurve.parse("12:00 42")
    assert {curve.value_at_minute(m) for m in range(0, 1440, 61)} == {42}


def test_uses_local_wall_clock_across_dst() -> None:
    curve = BrightnessCurve.parse("00:00 10\n12:00 100")
    # Spring forward in Paris: 2026-03-29 02:00 → 03:00
    before = datetime(2026, 3, 29, 1, 59, tzinfo=PARIS)
    after = (before.astimezone(ZoneInfo("UTC")) + timedelta(minutes=2)).astimezone(PARIS)
    assert after.hour == 3 and after.minute == 1
    assert curve.value_at(after) == pytest.approx(curve.value_at_minute(at(3, 1)))
    # Fall back: 2026-10-25 03:00 → 02:00, the repeated hour gives the same values
    first = datetime(2026, 10, 25, 2, 30, tzinfo=PARIS, fold=0)
    second = datetime(2026, 10, 25, 2, 30, tzinfo=PARIS, fold=1)
    assert first.utcoffset() != second.utcoffset()
    assert curve.value_at(first) == curve.value_at(second)
    # Evaluated in UTC the same instant would be wrong: the local time matters
    noon_local = datetime(2026, 7, 1, 12, 0, tzinfo=PARIS)
    assert curve.value_at(noon_local) == 100
    assert curve.value_at(noon_local.astimezone(ZoneInfo("UTC"))) != 100


def test_parse_and_format_roundtrip() -> None:
    curve = BrightnessCurve.parse("7h00 50 %\n 12:00=100; 20:30 , 35.5")
    assert curve.to_config() == [["07:00", 50], ["12:00", 100], ["20:30", 35.5]]
    assert BrightnessCurve.parse(curve.format()) == curve
    assert BrightnessCurve.from_config(curve.to_config()) == curve
    assert BrightnessCurve.from_config(None).to_config() == DEFAULT_CURVE_CONFIG


@pytest.mark.parametrize(
    "text",
    ["", "25:00 50", "07:00 0", "07:00 101", "07:00 50\n07:00 60", "noon 50", "07:61 10"],
)
def test_invalid_curves(text: str) -> None:
    with pytest.raises(CurveError):
        BrightnessCurve.parse(text)


def test_points_are_sorted() -> None:
    curve = BrightnessCurve([CurvePoint(600, 50), CurvePoint(60, 10)])
    assert [p.minute for p in curve.points] == [60, 600]
