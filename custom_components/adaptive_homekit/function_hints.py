# SPDX-License-Identifier: GPL-3.0-or-later
"""Suggested function of a light (main, ambient, decorative…) — never applied alone.

The hardware says what a light *is*, not what it is *for*: the same GU10 bulb
can be a main ceiling spot, a worktop light or an accent spot. A function is
therefore only *suggested*, from three clues in this order, and the user
accepts it or not:

1. the **name** the user gave the light ("Plafonnier", "Lampe de lecture",
   "Néon"…), the most explicit clue;
2. the **form** known by the model library (strip, neon, pendant, floor lamp…);
3. the **room** (kitchen, hallway, office…), the weakest clue.

Each suggestion carries its reason so that the user can judge it.
"""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Final
import unicodedata

CLUE_NAME: Final = "name"
CLUE_KIND: Final = "kind"
CLUE_ROOM: Final = "room"

# Name keywords (French and English, accents and case ignored), most specific
# function first: "plan de travail" wins over "travail", "plafonnier entrée"
# is a ceiling light before being in an entrance.
NAME_KEYWORDS: Final[tuple[tuple[str, tuple[str, ...]], ...]] = (
    (
        "functional",
        (
            "plan de travail",
            "worktop",
            "countertop",
            "counter",
            "miroir",
            "mirror",
            "vanity",
            "sous meuble",
            "under cabinet",
        ),
    ),
    ("reading", ("lecture", "liseuse", "reading")),
    ("work", ("bureau", "desk", "travail", "work")),
    (
        "main",
        (
            "plafonnier",
            "plafond",
            "ceiling",
            "suspension",
            "pendant",
            "lustre",
            "chandelier",
            "principal",
            "principale",
        ),
    ),
    ("circulation", ("couloir", "corridor", "hallway", "hall", "escalier", "stairs", "entree")),
    (
        "decorative",
        ("neon", "ruban", "strip", "guirlande", "deco", "decoration", "decorative", "accent"),
    ),
    (
        "indirect",
        ("indirect", "corniche", "cove", "uplight", "uplighter"),
    ),
    (
        "ambient",
        (
            "lampe",
            "lamp",
            "lampadaire",
            "floor",
            "ambiance",
            "ambient",
            "aura",
            "chevet",
            "bedside",
            "veilleuse",
        ),
    ),
)

# Form of the light (model library ``kind``).
KIND_FUNCTIONS: Final[dict[str, str]] = {
    "strip": "decorative",
    "rope": "decorative",
    "neon": "decorative",
    "light_bar": "decorative",
    "pendant": "main",
    "ceiling": "main",
    "panel": "main",
    "lamp": "ambient",
    "floor_lamp": "ambient",
    "table_lamp": "ambient",
}

# Room names (the weakest clue: a bulb in a kitchen is usually its main light).
ROOM_KEYWORDS: Final[tuple[tuple[str, tuple[str, ...]], ...]] = (
    ("circulation", ("couloir", "corridor", "hallway", "hall", "escalier", "stairs", "entree")),
    ("work", ("bureau", "office")),
    ("main", ("cuisine", "kitchen", "salle de bain", "bathroom", "buanderie", "laundry")),
)


@dataclass(frozen=True, slots=True)
class FunctionHint:
    """A suggested function and why."""

    function: str
    clue: str  # name / kind / room
    detail: str  # the matched word, form or room


def _normalise(text: str) -> str:
    text = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode()
    return " " + re.sub(r"[^a-z0-9]+", " ", text.lower()).strip() + " "


def _find(text: str, table: tuple[tuple[str, tuple[str, ...]], ...]) -> tuple[str, str] | None:
    normalised = _normalise(text)
    for function, words in table:
        for word in words:
            if f" {word} " in normalised:
                return function, word
    return None


def suggest_function(
    name: str | None, kind: str | None = None, room: str | None = None
) -> FunctionHint | None:
    """The function suggested for a light, or None when nothing points to one."""
    if name and (found := _find(name, NAME_KEYWORDS)):
        return FunctionHint(found[0], CLUE_NAME, found[1])
    if kind and kind in KIND_FUNCTIONS:
        return FunctionHint(KIND_FUNCTIONS[kind], CLUE_KIND, kind)
    if room and (found := _find(room, ROOM_KEYWORDS)):
        return FunctionHint(found[0], CLUE_ROOM, room)
    return None
