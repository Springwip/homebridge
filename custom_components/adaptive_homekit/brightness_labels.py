"""Labels for the dynamic texts of the Adaptive Brightness screens.

Static texts go through Home Assistant's translation files; the lists built at
runtime (lights, rooms, levels) are rendered here in the language configured
in Home Assistant (English or French).
"""

from __future__ import annotations

import unicodedata

from .brightness_profiles import LEVEL_FUNCTION, LEVEL_GLOBAL, LEVEL_LIGHT, LEVEL_ROOM

LABELS: dict[str, dict[str, str]] = {
    "en": {
        LEVEL_GLOBAL: "Global",
        LEVEL_ROOM: "Room",
        LEVEL_LIGHT: "Individual",
        LEVEL_FUNCTION: "Function",
        "fn_none": "none",
        "fn_ceiling": "Ceiling light",
        "fn_ambient": "Ambient lamp",
        "fn_reading": "Reading lamp",
        "fn_led_strip": "LED strip",
        "fn_indirect": "Indirect lighting",
        "function_line": "- **{name}** — profile: **{profile}** · lights: {lights}",
        "hw_not_in_library": "not in the library",
        "hw_ambiguous": "ambiguous: {count} possible models, choose one",
        "hw_unknown": "not identified",
        "hw_no_lumens": "lumens unknown",
        "hw_no_image": "_No product image in the library._",
        "hw_model_auto": "Automatic identification",
        "hw_conflict": "{field}: {used} ({used_source}) used, documentation says {other} ({other_source})",
        "conf_user": "user",
        "conf_reported": "reported by the device",
        "conf_official": "manufacturer documentation",
        "conf_retailer": "retailer",
        "conf_community": "community source",
        "conf_computed": "computed",
        "conf_estimated": "estimate",
        "conf_unknown": "unknown",
        "field_manufacturer": "Manufacturer",
        "field_name": "Commercial name",
        "field_model": "Model",
        "field_model_id": "Model ID",
        "field_model_numbers": "References",
        "field_hw_version": "Hardware version",
        "field_sw_version": "Firmware",
        "field_integration": "Integration",
        "field_technology": "Technology",
        "field_kind": "Type",
        "field_led_type": "LED type",
        "field_base": "Base",
        "field_length_m": "Length (m)",
        "field_lumens": "Luminous flux (lm)",
        "field_watts": "Power (W)",
        "field_efficacy": "Efficacy (lm/W)",
        "field_ct_min_k": "Warmest white (K)",
        "field_ct_max_k": "Coolest white (K)",
        "field_min_brightness_pct": "Minimum brightness (%)",
        "field_dimmable": "Dimmable",
        "field_color_modes": "Colour modes",
        "field_supports_transition": "Transitions",
        "field_effects": "Effects",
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
        LEVEL_FUNCTION: "Fonction",
        "fn_none": "aucune",
        "fn_ceiling": "Plafonnier",
        "fn_ambient": "Lampe d'ambiance",
        "fn_reading": "Lampe de lecture",
        "fn_led_strip": "Ruban LED",
        "fn_indirect": "Éclairage indirect",
        "function_line": "- **{name}** — profil : **{profile}** · éclairages : {lights}",
        "hw_not_in_library": "absent de la bibliothèque",
        "hw_ambiguous": "ambigu : {count} modèles possibles, choisissez",
        "hw_unknown": "non identifié",
        "hw_no_lumens": "lumens inconnus",
        "hw_no_image": "_Pas d'image du produit dans la bibliothèque._",
        "hw_model_auto": "Identification automatique",
        "hw_conflict": "{field} : {used} ({used_source}) utilisé, la documentation indique {other} ({other_source})",
        "conf_user": "utilisateur",
        "conf_reported": "remonté par l'appareil",
        "conf_official": "documentation constructeur",
        "conf_retailer": "revendeur",
        "conf_community": "source communautaire",
        "conf_computed": "calculé",
        "conf_estimated": "estimation",
        "conf_unknown": "inconnu",
        "field_manufacturer": "Fabricant",
        "field_name": "Nom commercial",
        "field_model": "Modèle",
        "field_model_id": "Model ID",
        "field_model_numbers": "Références",
        "field_hw_version": "Version matérielle",
        "field_sw_version": "Firmware",
        "field_integration": "Intégration",
        "field_technology": "Technologie",
        "field_kind": "Type",
        "field_led_type": "Type de LED",
        "field_base": "Culot",
        "field_length_m": "Longueur (m)",
        "field_lumens": "Flux lumineux (lm)",
        "field_watts": "Puissance (W)",
        "field_efficacy": "Efficacité (lm/W)",
        "field_ct_min_k": "Blanc le plus chaud (K)",
        "field_ct_max_k": "Blanc le plus froid (K)",
        "field_min_brightness_pct": "Luminosité minimale (%)",
        "field_dimmable": "Variable",
        "field_color_modes": "Modes de couleur",
        "field_supports_transition": "Transitions",
        "field_effects": "Effets",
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
