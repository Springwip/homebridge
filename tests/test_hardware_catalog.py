"""Hardware characteristics (sources, confidence, merge) and model matching."""

from __future__ import annotations

import pytest

from custom_components.adaptive_homekit.catalog import (
    Catalog,
    DeviceIdentity,
    MatchStatus,
    manufacturer_key,
    normalise,
)
from custom_components.adaptive_homekit.hardware import (
    UNKNOWN_MARK,
    Confidence,
    HardwareValue,
    confidence_for_source,
    merge_hardware,
)

HUE_URL = "https://www.philips-hue.com/en-gb/p/hue-white-and-colour-ambiance/8719514288157"
Z2M_URL = "https://www.zigbee2mqtt.io/devices/LED2101G4.html"


def sourced(value, url=HUE_URL, quote=None):
    return {"value": value, "source": url, "quote": quote}


LIBRARY = {
    "version": 3,
    "manufacturers": [
        {
            "manufacturer_key": "philips_hue",
            "manufacturer": "Signify (Philips Hue)",
            "models": [
                {
                    "key": "hue_lca001",
                    "name": "Hue White and Colour Ambiance E27 806 lm",
                    "model_numbers": ["9290022166"],
                    "ha_identifiers": ["LCA001", "Hue color lamp"],
                    "kind": "bulb",
                    "led_type": "rgbww",
                    "lumens": sourced(806),
                    "watts": sourced(9),
                    "ct_min_k": sourced(2000),
                    "ct_max_k": sourced(6500),
                },
                {
                    "key": "hue_lca003",
                    "name": "Hue White and Colour Ambiance E26 800 lm",
                    "ha_identifiers": ["LCA003", "Hue color lamp"],
                    "lumens": sourced(800),
                },
            ],
        },
        {
            "manufacturer_key": "ikea",
            "manufacturer": "IKEA",
            "models": [
                {
                    "key": "ikea_led2101g4",
                    "name": "TRÅDFRI LED bulb E27 806 lm WS globe",
                    "model_numbers": ["LED2101G4"],
                    "ha_identifiers": ["TRADFRI bulb E27 WS globe 806lm"],
                    "lumens": sourced(806, "https://www.ikea.com/gb/en/p/tradfri-x-30439202/"),
                    "ct_min_k": sourced(2200, Z2M_URL),
                    "ct_max_k": sourced(4000, Z2M_URL),
                },
                {
                    "key": "ikea_led2102g3",
                    "name": "TRÅDFRI LED bulb E27 1055 lm WS globe",
                    "model_numbers": ["LED2102G3"],
                    "ha_identifiers": ["TRADFRI bulb E27 WS globe 1055lm"],
                    "lumens": sourced(1055, "https://www.ikea.com/gb/en/p/tradfri-y-50439203/"),
                },
            ],
        },
        {
            "manufacturer_key": "govee",
            "manufacturer": "Govee",
            "models": [
                {
                    "key": "govee_h6008",
                    "name": "Govee Smart LED Bulb",
                    "model_numbers": ["H6008"],
                    "lumens": sourced(800, "https://us.govee.com/products/h6008"),
                },
            ],
        },
    ],
}


@pytest.fixture
def catalog() -> Catalog:
    return Catalog.from_dict(LIBRARY)


def test_normalise_and_manufacturers() -> None:
    assert normalise("TRÅDFRI bulb E27 WS-globe 1055lm") == "tradfribulbe27wsglobe1055lm"
    assert manufacturer_key("Signify Netherlands B.V.") == "philips_hue"
    assert manufacturer_key("IKEA of Sweden") == "ikea"
    assert manufacturer_key("TP-Link") == "tplink_tapo"
    assert manufacturer_key("OSRAM") == "ledvance"
    assert manufacturer_key("Acme Lighting") is None


@pytest.mark.parametrize(
    ("identity", "expected"),
    [
        # Hue integration: model_id + product name (shared by several bulbs)
        (
            DeviceIdentity(
                "Signify Netherlands B.V.", "Hue color lamp", "LCA001", integration="hue"
            ),
            "hue_lca001",
        ),
        # ZHA: Zigbee model string
        (
            DeviceIdentity("IKEA of Sweden", "TRADFRI bulb E27 WS globe 806lm", integration="zha"),
            "ikea_led2101g4",
        ),
        # Zigbee2MQTT: description (model) + model_id
        (
            DeviceIdentity(
                "IKEA", "TRADFRI bulb E27 806 lm (LED2101G4)", "LED2101G4", integration="mqtt"
            ),
            "ikea_led2101g4",
        ),
        # Govee: SKU as model
        (DeviceIdentity("Govee", "H6008", integration="govee_light_local"), "govee_h6008"),
    ],
)
def test_exact_identification(catalog: Catalog, identity, expected) -> None:
    result = catalog.match(identity)
    assert result.status is MatchStatus.EXACT
    assert result.best == expected


def test_similar_models_with_different_references(catalog: Catalog) -> None:
    """806 lm and 1055 lm TRÅDFRI globes are different products."""
    small = catalog.match(DeviceIdentity("IKEA of Sweden", "TRADFRI bulb E27 WS globe 806lm"))
    big = catalog.match(DeviceIdentity("IKEA of Sweden", "TRADFRI bulb E27 WS globe 1055lm"))
    assert (small.best, big.best) == ("ikea_led2101g4", "ikea_led2102g3")


def test_ambiguous_name_proposes_all_candidates(catalog: Catalog) -> None:
    """Without a model id, 'Hue color lamp' is several products: no arbitrary choice."""
    result = catalog.match(DeviceIdentity("Signify Netherlands B.V.", "Hue color lamp"))
    assert result.status is MatchStatus.AMBIGUOUS
    assert result.best is None
    assert {c.key for c in result.candidates} == {"hue_lca001", "hue_lca003"}


def test_unknown_and_wrong_manufacturer(catalog: Catalog) -> None:
    assert catalog.match(DeviceIdentity("IKEA of Sweden", "STOFTMOLN")).status is (
        MatchStatus.UNKNOWN
    )
    # the right reference with another manufacturer is not accepted
    assert catalog.match(DeviceIdentity("Govee", "LCA001")).status is MatchStatus.UNKNOWN
    assert catalog.match(DeviceIdentity()).status is MatchStatus.UNKNOWN


def test_partial_and_unconfirmed_manufacturer(catalog: Catalog) -> None:
    partial = catalog.match(DeviceIdentity("Govee", "Govee H6008 bulb v2"))
    assert partial.best == "govee_h6008"
    unconfirmed = catalog.match(DeviceIdentity(None, "LED2101G4"))
    assert unconfirmed.status is MatchStatus.PROBABLE
    assert unconfirmed.best == "ikea_led2101g4"


def test_entity_or_device_name_is_never_used(catalog: Catalog) -> None:
    """Only manufacturer / model / model id are compared."""
    identity = DeviceIdentity("IKEA of Sweden", None, None)
    assert catalog.match(identity).status is MatchStatus.UNKNOWN


def test_sources_and_confidence() -> None:
    assert confidence_for_source(HUE_URL) is Confidence.OFFICIAL
    assert confidence_for_source("https://www.ikea.com/fr/fr/p/x") is Confidence.OFFICIAL
    assert confidence_for_source(Z2M_URL) is Confidence.COMMUNITY
    assert confidence_for_source("https://www.amazon.fr/dp/B0") is Confidence.RETAILER
    assert confidence_for_source(None) is Confidence.ESTIMATED


def test_documented_fields_keep_their_source(catalog: Catalog) -> None:
    fields = catalog.models["ikea_led2101g4"].fields()
    assert fields["lumens"].value == 806 and fields["lumens"].confidence is Confidence.OFFICIAL
    assert fields["ct_min_k"].confidence is Confidence.COMMUNITY
    assert "watts" not in fields  # never invented


def test_merge_precedence_and_conflicts(catalog: Catalog) -> None:
    reported = {
        "ct_min_k": HardwareValue(2202, Confidence.REPORTED, "Home Assistant (hue)"),
        "ct_max_k": HardwareValue(4500, Confidence.REPORTED, "Home Assistant (hue)"),
        "supports_transition": HardwareValue(True, Confidence.REPORTED, "Home Assistant (hue)"),
    }
    documented = catalog.models["hue_lca001"].fields()
    profile = merge_hardware(reported, documented)
    assert profile.get("ct_min_k") == 2202  # reported value wins (2202 vs 2000: conflict)
    assert profile.confidence("ct_min_k") is Confidence.REPORTED
    assert profile.lumens == 806 and profile.confidence("lumens") is Confidence.OFFICIAL
    assert profile.get("efficacy") == pytest.approx(89.6)
    assert profile.confidence("efficacy") is Confidence.COMPUTED
    conflicts = {c.field for c in profile.conflicts}
    assert conflicts == {"ct_min_k", "ct_max_k"}  # 2202 vs 2000, 4500 vs 6500


def test_close_values_are_not_conflicts() -> None:
    profile = merge_hardware(
        {"ct_min_k": HardwareValue(2000, Confidence.REPORTED, "ha")},
        {"ct_min_k": HardwareValue(2020, Confidence.OFFICIAL, "doc")},
    )
    assert profile.conflicts == []


def test_user_overrides_and_unknown(catalog: Catalog) -> None:
    documented = catalog.models["hue_lca001"].fields()
    profile = merge_hardware({}, documented, {"lumens": 750, "watts": UNKNOWN_MARK})
    assert profile.get("lumens") == 750 and profile.confidence("lumens") is Confidence.USER
    assert profile.get("watts") is None and profile.confidence("watts") is Confidence.UNKNOWN
    assert "efficacy" not in profile.values  # cannot be computed without watts


def test_catalog_merge_user_models_win(catalog: Catalog) -> None:
    user = Catalog.from_dict(
        {
            "manufacturers": [
                {
                    "manufacturer_key": "govee",
                    "manufacturer": "Govee",
                    "models": [
                        {
                            "key": "govee_h6008",
                            "name": "My corrected H6008",
                            "model_numbers": ["H6008"],
                        }
                    ],
                }
            ]
        },
        origin="user",
    )
    merged = catalog.merged_with(user)
    assert merged.models["govee_h6008"].name == "My corrected H6008"
    assert merged.version == 3


@pytest.mark.parametrize(
    ("reported", "expected"),
    [
        ("LUMI", "aqara"),
        ("Aqara", "aqara"),
        ("Paulmann Licht GmbH", "paulmann"),
        ("MLI", "mueller_licht"),
        ("Müller-Licht", "mueller_licht"),
        ("Shelly", "shelly"),
        ("Signify Netherlands B.V.", "philips_hue"),
        ("XYZ Luminaires", None),  # "lumi" is a whole word only
        ("Smlight", None),
    ],
)
def test_manufacturer_names(reported: str, expected: str | None) -> None:
    from custom_components.adaptive_homekit.catalog import manufacturer_key

    assert manufacturer_key(reported) == expected
