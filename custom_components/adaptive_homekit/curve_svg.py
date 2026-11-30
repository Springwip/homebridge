# SPDX-License-Identifier: GPL-3.0-or-later
"""SVG rendering of a 24 h brightness curve (shown in the configuration UI).

Also used for the solar engine: the target computed over today is passed as
a dense curve (no point markers) with the sun's elevation drawn on a second
scale (right axis), so one can see how the target follows the sun.
"""

from __future__ import annotations

from html import escape

from .brightness_curve import MINUTES_PER_DAY, BrightnessCurve

WIDTH, HEIGHT = 640, 240
LEFT, RIGHT, TOP, BOTTOM = 44, 40, 14, 30
SUN = "#f5a623"
SUN_MIN, SUN_MAX = -30.0, 90.0  # elevation scale (degrees)
PLOT_W, PLOT_H = WIDTH - LEFT - RIGHT, HEIGHT - TOP - BOTTOM
ACCENT = "#03a9f4"  # Home Assistant primary colour
MUTED = "#8a8f98"  # readable on light and dark themes


def _x(minute: float) -> float:
    return LEFT + minute / MINUTES_PER_DAY * PLOT_W


def _y(percent: float) -> float:
    return TOP + (1 - percent / 100) * PLOT_H


def _y_sun(elevation: float) -> float:
    ratio = (min(SUN_MAX, max(SUN_MIN, elevation)) - SUN_MIN) / (SUN_MAX - SUN_MIN)
    return TOP + (1 - ratio) * PLOT_H


def _sun_parts(sun: list[tuple[int, float]]) -> list[str]:
    """Night shading (below −6°), horizon, right axis and the elevation line."""
    parts = []
    step = (sun[1][0] - sun[0][0]) if len(sun) > 1 else 15
    for minute, elevation in sun:
        if elevation < -6:
            parts.append(
                f'<rect x="{_x(minute):.1f}" y="{TOP}" width="{_x(step) - LEFT + 0.5:.1f}" '
                f'height="{PLOT_H}" fill="{MUTED}" fill-opacity="0.08"/>'
            )
    for degrees in (0, 30, 60):
        y = _y_sun(degrees)
        parts.append(
            f'<text x="{WIDTH - RIGHT + 4}" y="{y + 4:.1f}" fill="{SUN}">{degrees}°</text>'
        )
    y0 = _y_sun(0)
    parts.append(
        f'<line x1="{LEFT}" y1="{y0:.1f}" x2="{WIDTH - RIGHT}" y2="{y0:.1f}" '
        f'stroke="{SUN}" stroke-opacity="0.5"/>'
    )
    path = " ".join(
        f"{'M' if i == 0 else 'L'}{_x(m):.1f},{_y_sun(e):.1f}" for i, (m, e) in enumerate(sun)
    )
    parts.append(
        f'<path d="{path}" fill="none" stroke="{SUN}" stroke-width="1.5" stroke-dasharray="3 3"/>'
    )
    return parts


def render_curve_svg(
    curve: BrightnessCurve,
    now_minute: int | None = None,
    minimum: float | None = None,
    maximum: float | None = None,
    show_points: bool = True,
    sun: list[tuple[int, float]] | None = None,
) -> str:
    """Return an SVG chart: interpolated curve, points, limits, current time.

    ``sun``: (local minute, elevation) samples drawn on the right-hand scale.
    """
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {WIDTH} {HEIGHT}" '
        f'width="{WIDTH}" height="{HEIGHT}" font-family="sans-serif" font-size="11">',
        f"<title>{escape(curve.format().replace(chr(10), ', '))}</title>",
    ]
    for pct in (0, 25, 50, 75, 100):
        y = _y(pct)
        parts.append(
            f'<line x1="{LEFT}" y1="{y:.1f}" x2="{WIDTH - RIGHT}" y2="{y:.1f}" '
            f'stroke="{MUTED}" stroke-opacity="0.25"/>'
            f'<text x="{LEFT - 6}" y="{y + 4:.1f}" text-anchor="end" fill="{MUTED}">{pct}%</text>'
        )
    for hour in range(0, 25, 3):
        x = _x(hour * 60)
        parts.append(
            f'<line x1="{x:.1f}" y1="{TOP}" x2="{x:.1f}" y2="{TOP + PLOT_H}" '
            f'stroke="{MUTED}" stroke-opacity="0.15"/>'
            f'<text x="{x:.1f}" y="{HEIGHT - 10}" text-anchor="middle" fill="{MUTED}">'
            f"{hour:02d}h</text>"
        )
    if minimum is not None or maximum is not None:
        low = 1 if minimum is None else minimum
        high = 100 if maximum is None else maximum
        parts.append(
            f'<rect x="{LEFT}" y="{_y(high):.1f}" width="{PLOT_W}" '
            f'height="{max(0.0, _y(low) - _y(high)):.1f}" fill="{ACCENT}" fill-opacity="0.07"/>'
        )
        for value in (low, high):
            parts.append(
                f'<line x1="{LEFT}" y1="{_y(value):.1f}" x2="{WIDTH - RIGHT}" '
                f'y2="{_y(value):.1f}" stroke="{ACCENT}" stroke-dasharray="4 4" '
                'stroke-opacity="0.6"/>'
            )

    if sun:
        parts.extend(_sun_parts(sun))
    samples = [
        (minute, curve.value_at_minute(minute)) for minute in range(0, MINUTES_PER_DAY + 1, 5)
    ]
    path = " ".join(
        f"{'M' if i == 0 else 'L'}{_x(m):.1f},{_y(v):.1f}" for i, (m, v) in enumerate(samples)
    )
    area = f"{path} L{_x(MINUTES_PER_DAY):.1f},{_y(0):.1f} L{_x(0):.1f},{_y(0):.1f} Z"
    parts.append(f'<path d="{area}" fill="{ACCENT}" fill-opacity="0.12"/>')
    parts.append(f'<path d="{path}" fill="none" stroke="{ACCENT}" stroke-width="2.5"/>')
    for point in curve.points if show_points else ():
        parts.append(
            f'<circle cx="{_x(point.minute):.1f}" cy="{_y(point.brightness):.1f}" r="4" '
            f'fill="{ACCENT}" stroke="white" stroke-width="1.5">'
            f"<title>{point.label} — {point.brightness:g}%</title></circle>"
        )
    if now_minute is not None:
        x = _x(now_minute % MINUTES_PER_DAY)
        value = curve.value_at_minute(now_minute)
        parts.append(
            f'<line x1="{x:.1f}" y1="{TOP}" x2="{x:.1f}" y2="{TOP + PLOT_H}" '
            'stroke="#ff9800" stroke-width="1.5"/>'
            f'<circle cx="{x:.1f}" cy="{_y(value):.1f}" r="5" fill="#ff9800"/>'
            f'<text x="{min(x + 6, WIDTH - RIGHT - 40):.1f}" y="{TOP + 12}" fill="#ff9800">'
            f"{value:.0f}%</text>"
        )
    parts.append("</svg>")
    return "".join(parts)
