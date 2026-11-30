"""Labels for the dynamic texts of the Adaptive Brightness screens.

Static texts go through Home Assistant's translation files; the lists built at
runtime (lights, rooms, levels) are rendered here in the language configured
in Home Assistant (English or French).
"""

from __future__ import annotations

import unicodedata

from .brightness_profiles import LEVEL_GLOBAL, LEVEL_LIGHT, LEVEL_ROOM

LABELS: dict[str, dict[str, str]] = {
    "en": {
        LEVEL_GLOBAL: "Global",
        LEVEL_ROOM: "Room",
        LEVEL_LIGHT: "Individual",
        "enabled": "enabled",
        "disabled": "disabled",
        "running": "running",
        "stopped": "stopped",
        "automatic": "✅ automatic",
        "off_state": "⛔ disabled",
        "suspended": "⏸ suspended until {time} ({source})",
        "light_off": "off",
        "no_brightness": "no brightness control",
        "light_line": "- **{name}** — {current} → target **{target} %** · room: {room} · "
        "profile: **{level}** · {state}",
        "room_line": "- **{name}** — profile: **{profile}** · limits {min}–{max} % · "
        "lights: {lights}",
        "room_profile_custom": "Room",
        "room_profile_global": "Global (inherited)",
        "no_light": "no exposed light",
        "no_room": "- *No room* — profile: **Global** · lights: {lights}",
        "lights_line": "- **{name}** — profile: **{level}** · room: {room}",
        "manual": " (manual)",
        "none": "—",
        "yes": "yes",
        "no": "no",
        "suggestion": "Suggested night minimum for this kind of room: **{value} %** "
        "(a preference, not a hardware limit; enter it in *Minimum brightness* to use it).",
        "source_homekit": "HomeKit",
        "source_home_assistant_user": "Home Assistant user",
        "source_home_assistant_automation": "automation",
        "source_external": "outside Home Assistant",
        "source_service": "service",
    },
    "fr": {
        LEVEL_GLOBAL: "Global",
        LEVEL_ROOM: "Pièce",
        LEVEL_LIGHT: "Individuel",
        "enabled": "activé",
        "disabled": "désactivé",
        "running": "en fonctionnement",
        "stopped": "arrêté",
        "automatic": "✅ automatique",
        "off_state": "⛔ désactivé",
        "suspended": "⏸ suspendu jusqu'à {time} ({source})",
        "light_off": "éteinte",
        "no_brightness": "pas de réglage de luminosité",
        "light_line": "- **{name}** — {current} → cible **{target} %** · pièce : {room} · "
        "profil : **{level}** · {state}",
        "room_line": "- **{name}** — profil : **{profile}** · bornes {min}–{max} % · "
        "éclairages : {lights}",
        "room_profile_custom": "Pièce",
        "room_profile_global": "Global (hérité)",
        "no_light": "aucun éclairage exposé",
        "no_room": "- *Sans pièce* — profil : **Global** · éclairages : {lights}",
        "lights_line": "- **{name}** — profil : **{level}** · pièce : {room}",
        "manual": " (manuelle)",
        "none": "—",
        "yes": "oui",
        "no": "non",
        "suggestion": "Minimum nocturne suggéré pour ce type de pièce : **{value} %** "
        "(une préférence, pas une limite matérielle ; saisissez-le dans *Luminosité minimale* "
        "pour l'utiliser).",
        "source_homekit": "HomeKit",
        "source_home_assistant_user": "utilisateur Home Assistant",
        "source_home_assistant_automation": "automatisation",
        "source_external": "hors Home Assistant",
        "source_service": "service",
    },
}

# Indicative night minimums per kind of room (from the specification). They
# are only *suggested* in the room form, never applied automatically.
ROOM_SUGGESTIONS: tuple[tuple[tuple[str, ...], int], ...] = (
    (("salle a manger", "dining"), 40),
    (("salle de bain", "salle d'eau", "bathroom", "shower"), 20),
    (("chambre", "bedroom", "nursery"), 5),
    (("salon", "sejour", "living", "lounge"), 25),
    (("entree", "entrance", "entry", "foyer"), 35),
    (("couloir", "corridor", "hallway", "hall"), 25),
    (("cuisine", "kitchen"), 35),
    (("bureau", "office", "study"), 30),
)


def language(hass_language: str | None) -> str:
    """Language used for the dynamic texts."""
    return "fr" if (hass_language or "").lower().startswith("fr") else "en"


def label(lang: str, key: str, **kwargs: object) -> str:
    """Localised label."""
    text = LABELS.get(lang, LABELS["en"]).get(key) or LABELS["en"].get(key, key)
    return text.format(**kwargs) if kwargs else text


def _normalise(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text.lower())
    return "".join(char for char in decomposed if not unicodedata.combining(char))


def suggested_minimum(room_name: str) -> int | None:
    """Indicative night minimum for a room name (e.g. 'Chambre' → 5 %)."""
    name = _normalise(room_name)
    for keywords, value in ROOM_SUGGESTIONS:
        if any(keyword in name for keyword in keywords):
            return value
    return None
