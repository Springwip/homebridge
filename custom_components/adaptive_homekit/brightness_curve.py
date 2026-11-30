# SPDX-License-Identifier: GPL-3.0-or-later
"""24 hour brightness curve with linear interpolation (Adaptive Brightness).

Independent from Home Assistant so it can be unit tested in isolation.

Times are *local wall-clock* times (minutes since local midnight). Using the
wall clock keeps the curve meaningful across daylight saving time changes:
"20:00 → 40 %" means 40 % at 20:00 on the clock, whatever the UTC offset.
On the day the clocks go back, the repeated hour simply yields the same values
twice; on the day they go forward, the skipped hour is never evaluated.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from itertools import pairwise
import re
from typing import Any

MINUTES_PER_DAY = 1440
MIN_BRIGHTNESS = 1
MAX_BRIGHTNESS = 100

DEFAULT_CURVE_CONFIG: list[list[Any]] = [
    ["00:00", 5],
    ["02:00", 5],
    ["05:00", 10],
    ["06:00", 30],
    ["08:00", 75],
    ["12:00", 100],
    ["15:00", 90],
    ["17:00", 70],
    ["20:00", 40],
    ["22:00", 20],
    ["23:00", 10],
]

_POINT_RE = re.compile(r"^\s*(\d{1,2})[:h](\d{2})\s*[=: ,\t]\s*(\d+(?:[.,]\d+)?)\s*%?\s*$")


class CurveError(ValueError):
    """Invalid curve definition."""


@dataclass(frozen=True, slots=True)
class CurvePoint:
    """One point: minutes since local midnight and brightness in percent."""

    minute: int
    brightness: float

    @property
    def label(self) -> str:
        """HH:MM."""
        return f"{self.minute // 60:02d}:{self.minute % 60:02d}"


def parse_time(value: str) -> int:
    """'07:30' / '7h30' / '07:30:00' -> minutes since midnight."""
    match = re.fullmatch(r"\s*(\d{1,2})[:h](\d{2})(?::\d{2})?\s*", str(value))
    if not match:
        raise CurveError(f"Invalid time {value!r} (expected HH:MM)")
    hours, minutes = int(match.group(1)), int(match.group(2))
    if hours > 23 or minutes > 59:
        raise CurveError(f"Invalid time {value!r}")
    return hours * 60 + minutes


class BrightnessCurve:
    """A daily brightness curve, interpolated linearly and wrapping at midnight."""

    __slots__ = ("points",)

    def __init__(self, points: Iterable[CurvePoint]) -> None:
        ordered = sorted(points, key=lambda point: point.minute)
        if not ordered:
            raise CurveError("A curve needs at least one point")
        minutes = [point.minute for point in ordered]
        if len(set(minutes)) != len(minutes):
            raise CurveError("Two points use the same time")
        for point in ordered:
            if not 0 <= point.minute < MINUTES_PER_DAY:
                raise CurveError(f"Invalid time {point.minute}")
            if not MIN_BRIGHTNESS <= point.brightness <= MAX_BRIGHTNESS:
                raise CurveError(
                    f"Brightness {point.brightness} at {point.label} must be between "
                    f"{MIN_BRIGHTNESS} and {MAX_BRIGHTNESS} %"
                )
        self.points: tuple[CurvePoint, ...] = tuple(ordered)

    # ------------------------------------------------------------ (de)serialise

    @classmethod
    def from_config(cls, config: Sequence[Sequence[Any]] | None) -> BrightnessCurve:
        """Build from the stored form ``[["07:00", 50], ...]``."""
        if not config:
            config = DEFAULT_CURVE_CONFIG
        try:
            return cls(CurvePoint(parse_time(t), float(b)) for t, b in config)
        except (TypeError, ValueError) as err:
            if isinstance(err, CurveError):
                raise
            raise CurveError(f"Invalid curve: {err}") from err

    @classmethod
    def default(cls) -> BrightnessCurve:
        """The built-in default curve."""
        return cls.from_config(DEFAULT_CURVE_CONFIG)

    @classmethod
    def parse(cls, text: str) -> BrightnessCurve:
        """Parse user input: one ``HH:MM value`` per line (or ``;`` separated).

        Accepted forms: ``07:00 50``, ``07:00=50``, ``7h00 50 %``.
        """
        points = []
        for raw in re.split(r"[\n;]+", text or ""):
            if not raw.strip():
                continue
            match = _POINT_RE.match(raw)
            if not match:
                raise CurveError(f"Cannot read {raw.strip()!r} (expected 'HH:MM value')")
            minute = parse_time(f"{match.group(1)}:{match.group(2)}")
            points.append(CurvePoint(minute, float(match.group(3).replace(",", "."))))
        return cls(points)

    def to_config(self) -> list[list[Any]]:
        """Stored form."""
        return [[point.label, _clean_number(point.brightness)] for point in self.points]

    def format(self) -> str:
        """Text form for the editor (one point per line)."""
        return "\n".join(
            f"{point.label} {_clean_number(point.brightness)}" for point in self.points
        )

    def __eq__(self, other: object) -> bool:
        return isinstance(other, BrightnessCurve) and self.points == other.points

    def __hash__(self) -> int:
        return hash(self.points)

    def __repr__(self) -> str:
        return f"BrightnessCurve({self.format()!r})"

    # -------------------------------------------------------------- evaluation

    def value_at_minute(self, minute: float) -> float:
        """Brightness (%) at ``minute`` minutes after local midnight."""
        minute = minute % MINUTES_PER_DAY
        points = self.points
        if len(points) == 1:
            return points[0].brightness
        for current, following in pairwise(points):
            if current.minute <= minute < following.minute:
                return _lerp(current, following.minute, following.brightness, minute)
        # Between the last point of the day and the first one of the next day.
        last, first = points[-1], points[0]
        if minute < first.minute:
            minute += MINUTES_PER_DAY
        return _lerp(last, first.minute + MINUTES_PER_DAY, first.brightness, minute)

    def value_at(self, local_time: datetime) -> float:
        """Brightness (%) at a *local* (wall-clock) time."""
        minute = local_time.hour * 60 + local_time.minute + local_time.second / 60
        return self.value_at_minute(minute)


def _lerp(start: CurvePoint, end_minute: float, end_value: float, minute: float) -> float:
    span = end_minute - start.minute
    if span <= 0:
        return start.brightness
    ratio = (minute - start.minute) / span
    return start.brightness + (end_value - start.brightness) * ratio


def _clean_number(value: float) -> float | int:
    return int(value) if float(value).is_integer() else round(value, 2)
