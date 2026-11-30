# SPDX-License-Identifier: GPL-3.0-or-later
"""Generate docs/CATALOG.md from device_library.json (run after editing the library).

python3 scripts/catalog_doc.py
"""

from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).parents[1]
LIBRARY = ROOT / "custom_components/adaptive_homekit/device_library.json"
OUTPUT = ROOT / "docs/CATALOG.md"


def _value(raw: object, unit: str = "") -> str:
    if not isinstance(raw, dict) or raw.get("value") is None:
        return "—"
    value = raw["value"]
    text = (
        f"{value:g}"
        if isinstance(value, int | float) and not isinstance(value, bool)
        else str(value)
    )
    flag = {"retailer": " ᴿ", "computed": " ᶜ", "community": " ᶜᵒ"}.get(
        str(raw.get("confidence")), ""
    )
    return f"{text}{unit}{flag}"


def _kelvin(model: dict) -> str:
    low, high = _value(model.get("ct_min_k")), _value(model.get("ct_max_k"))
    if low == high == "—":
        return "—"
    return low if low == high else f"{low}–{high}"


def render(library: dict) -> str:
    makers = library["manufacturers"]
    total = sum(len(m["models"]) for m in makers)
    lines = [
        "# Model library",
        "",
        f"Generated from `device_library.json` (version {library['version']}, "
        f"{library['generated']}) by `scripts/catalog_doc.py`: **{total} models, "
        f"{len(makers)} manufacturers**. Do not edit by hand.",
        "",
        "Every value comes from a fetched source with a verbatim quote (see the JSON). Values are "
        "official unless marked ᴿ (retailer), ᶜ (computed from official values) or ᶜᵒ "
        "(community). — means not published or not reliable: nothing is estimated. "
        "*Home Assistant identifiers* are the strings integrations report as model / model id; "
        "a model without one can still be chosen by hand.",
        "",
        "| Manufacturer | Models |",
        "|---|---|",
    ]
    lines += [f"| {m['manufacturer']} | {len(m['models'])} |" for m in makers]
    for maker in makers:
        lines += [
            "",
            f"## {maker['manufacturer']}",
            "",
            "| Model | References | Home Assistant identifiers | lm | W | K |",
            "|---|---|---|---|---|---|",
        ]
        for model in sorted(maker["models"], key=lambda m: m["name"].casefold()):
            refs = ", ".join(model.get("model_numbers") or []) or "—"
            ids = ", ".join(f"`{i}`" for i in model.get("ha_identifiers") or []) or "—"
            lines.append(
                f"| {model['name']} | {refs} | {ids} | {_value(model.get('lumens'))} "
                f"| {_value(model.get('watts'))} | {_kelvin(model)} |"
            )
    return "\n".join(lines) + "\n"


def main() -> None:
    OUTPUT.write_text(render(json.loads(LIBRARY.read_text(encoding="utf-8"))), encoding="utf-8")


if __name__ == "__main__":
    main()
