"""The bundled model library: sources, integrity and real identifiers."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from custom_components.adaptive_homekit.catalog import (
    MANUFACTURERS,
    Catalog,
    DeviceIdentity,
    MatchStatus,
    normalise,
)
from custom_components.adaptive_homekit.hardware import Confidence

PATH = Path(__file__).parents[1] / "custom_components/adaptive_homekit/device_library.json"
RAW = json.loads(PATH.read_text())
CATALOG = Catalog.from_dict(RAW)
SOURCED = ("lumens", "watts", "ct_min_k", "ct_max_k", "dimmable", "min_brightness_pct", "length_m")


def test_every_value_has_a_source_and_a_quote() -> None:
    for maker in RAW["manufacturers"]:
        for model in maker["models"]:
            for name in SOURCED:
                value = model.get(name)
                if value is None:
                    continue
                assert isinstance(value, dict), (model["key"], name)
                assert value["source"].startswith("https://"), (model["key"], name)
                assert value.get("quote"), (model["key"], name)


def test_library_covers_requested_manufacturers() -> None:
    makers = {m.manufacturer_key for m in CATALOG.models.values()}
    assert makers == {
        "philips_hue",
        "ikea",
        "govee",
        "wiz",
        "nanoleaf",
        "lifx",
        "yeelight",
        "tplink_tapo",
        "ledvance",
        "aqara",
        "paulmann",
        "mueller_licht",
        "shelly",
    }
    ikea = {m.data.get("range") for m in CATALOG.for_manufacturer("ikea")}
    assert {"TRÅDFRI", "KAJPLATS", "FLOALT"} <= ikea


def test_manufacturer_names_are_not_identifiers() -> None:
    """A bare brand ("IKEA of Sweden") would match every product of that brand."""
    brands = {normalise(alias) for _name, aliases in MANUFACTURERS.values() for alias in aliases}
    brands |= {"ikeaofsweden", "signifynetherlandsbv"}
    for model in CATALOG.models.values():
        for identifier in model.identifiers:
            assert normalise(identifier) not in brands, (model.key, identifier)


def test_confidence_levels() -> None:
    lca022 = CATALOG.models["philips_hue_lca022"].fields()
    assert lca022["lumens"].confidence is Confidence.OFFICIAL
    eprel = CATALOG.models["ikea_led1924g9"].fields()
    assert eprel["lumens"].confidence is Confidence.OFFICIAL  # EPREL (manufacturer filing)
    assert eprel["ct_min_k"].confidence is Confidence.COMMUNITY  # zigbee2mqtt.io
    retail = CATALOG.models["govee_h6009"].fields()
    assert retail["watts"].confidence is Confidence.RETAILER


@pytest.mark.parametrize(
    ("identity", "expected"),
    [
        (
            DeviceIdentity(
                "Signify Netherlands B.V.", "Hue color lamp", "LCA006", integration="hue"
            ),
            "philips_hue_lca006",
        ),
        (
            DeviceIdentity(
                "Signify Netherlands B.V.", "Hue white lamp", "LWA011", integration="hue"
            ),
            "philips_hue_lwa011",
        ),
        (DeviceIdentity("Philips", "LTG002", integration="zha"), "philips_hue_ltg002"),
        (
            DeviceIdentity("IKEA of Sweden", "TRADFRI bulb E27 CWS 806lm", integration="zha"),
            "ikea_led1924g9",
        ),
        (
            DeviceIdentity(
                "IKEA", "TRADFRI bulb E14 470 lm (LED2101G4)", "LED2101G4", integration="mqtt"
            ),
            "ikea_led2101g4",
        ),
        (
            DeviceIdentity("IKEA of Sweden", "KAJPLATS GU10 CWS 575lm", integration="matter"),
            "ikea_led2410r5",
        ),
        (
            DeviceIdentity("IKEA of Sweden", "FLOALT panel WS 30x30", integration="zha"),
            "ikea_l1527",
        ),
        (DeviceIdentity("Govee", "H6008", integration="govee_light_local"), "govee_h6008"),
        (DeviceIdentity("TP-Link", "L530E", integration="tplink"), "tplink_tapo_l530e"),
        (
            DeviceIdentity("LEDVANCE", "A60S RGBW", integration="zha"),
            "ledvance_smart_zb_classic_a60_rgbw_e27",
        ),
        (DeviceIdentity("LIFX", "LIFX Z", integration="lifx"), "lifx_supercolor_lightstrip_80"),
    ],
)
def test_real_identifiers(identity: DeviceIdentity, expected: str) -> None:
    result = CATALOG.match(identity)
    assert result.status is MatchStatus.EXACT, result
    assert result.best == expected


def test_same_range_different_products() -> None:
    gu10_ww = CATALOG.match(DeviceIdentity("IKEA of Sweden", "TRADFRI bulb GU10 WW 345lm")).best
    gu10_cws = CATALOG.match(DeviceIdentity("IKEA of Sweden", "TRADFRI bulb GU10 CWS 345lm")).best
    assert (gu10_ww, gu10_cws) == ("ikea_led2104r3", "ikea_led2110r3")
    panel = CATALOG.models["ikea_l1529"].fields()  # 60x60: never copied from the 30x30
    assert "lumens" not in panel


def test_names_never_give_lumens() -> None:
    """The Matter name says 575lm, the official rating is 470 lm."""
    fields = CATALOG.models["ikea_led2410r5"].fields()
    assert fields["lumens"].value == 470


def test_models_without_ha_identifiers_need_a_manual_choice() -> None:
    result = CATALOG.match(DeviceIdentity("Yeelight", "color4", integration="yeelight"))
    assert result.status is MatchStatus.UNKNOWN


@pytest.mark.parametrize(
    ("manufacturer", "model", "key", "lumens"),
    [
        # As reported by Home Assistant on a real installation (Govee, Hue, ZHA).
        ("Govee", "H600D", "govee_h600d", 443),
        ("Govee", "H6072", "govee_h6072", 1500),
        ("Govee", "H61A2", "govee_h61a2", None),
        ("Govee", "H619A", "govee_h619a", 650),
        ("Signify Netherlands B.V.", "LLC014", "philips_hue_llc014", 120),
        ("IKEA of Sweden", "Pendant lamp WW", "ikea_pilskott", 1100),
    ],
)
def test_real_installation_identifiers(manufacturer, model, key, lumens) -> None:
    result = CATALOG.match(DeviceIdentity(manufacturer=manufacturer, model=model))
    assert result.status is MatchStatus.EXACT and result.best == key
    fields = CATALOG.models[key].fields()
    assert (fields["lumens"].value if "lumens" in fields else None) == lumens


def test_strip_lumens_per_metre_are_marked_computed() -> None:
    lumens = CATALOG.models["govee_h619a"].fields()["lumens"]
    assert lumens.confidence is Confidence.COMPUTED and "130lm/m" in lumens.quote


def test_keys_are_unique() -> None:
    """A duplicated key would silently replace a model when the library loads."""
    keys = [model["key"] for maker in RAW["manufacturers"] for model in maker["models"]]
    assert len(keys) == len(set(keys)), sorted(k for k in keys if keys.count(k) > 1)


def test_manufacturers_are_known() -> None:
    """Every library manufacturer can be recognised from what integrations report."""
    for maker in RAW["manufacturers"]:
        assert maker["manufacturer_key"] in MANUFACTURERS, maker["manufacturer_key"]


def test_shared_identifiers_are_declared() -> None:
    """An identifier used by two models makes them ambiguous: it must be on purpose.

    Generic Zigbee strings shared by several products are allowed only when both
    models say so in their notes ("shared" / "generic"), so that the user is asked
    to choose instead of being given a wrong model.
    """
    owners: dict[tuple[str, str], list[dict]] = {}
    for maker in RAW["manufacturers"]:
        for model in maker["models"]:
            for identifier in {
                normalise(i)
                for i in (model.get("model_numbers") or []) + (model.get("ha_identifiers") or [])
            }:
                owners.setdefault((maker["manufacturer_key"], identifier), []).append(model)
    for (maker, identifier), models in owners.items():
        if len(models) < 2:
            continue
        for model in models:
            notes = (model.get("notes") or "").casefold()
            assert "shared" in notes or "generic" in notes, (maker, identifier, model["key"])


def test_ambiguity_instead_of_a_wrong_model() -> None:
    """Shared identifiers give a choice, never an arbitrary model."""
    shared: dict[tuple[str, str], set[str]] = {}
    for model in CATALOG.models.values():
        for identifier in model.identifiers:
            shared.setdefault((model.manufacturer_key, identifier), set()).add(model.key)
    for (maker, identifier), keys in shared.items():
        if len(keys) < 2:
            continue
        display = MANUFACTURERS[maker][1][0]
        result = CATALOG.match(DeviceIdentity(manufacturer=display, model=identifier))
        assert result.status is MatchStatus.AMBIGUOUS, (maker, identifier)
        assert {c.key for c in result.candidates} >= keys


# What ZHA / Zigbee2MQTT / the native integrations report for the models added in library v4.
EXACT_V4 = [
    # Aqara: ZHA reports the Zigbee model id, Zigbee2MQTT "description (model)"
    (DeviceIdentity("LUMI", "lumi.light.agl003"), "aqara_lb_l02d"),
    (DeviceIdentity("Aqara", "Light bulb T2 E27 (T2_E27)"), "aqara_lb_l02d"),
    (DeviceIdentity("LUMI", "lumi.light.agl006"), "aqara_t2_gu10_cct"),
    (DeviceIdentity("LUMI", "lumi.light.acn132"), "aqara_rls_k01d"),
    (DeviceIdentity("LUMI", "lumi.light.acn032"), "aqara_cl_l02d"),
    # Philips Hue: model ids
    (DeviceIdentity("Signify Netherlands B.V.", "915005987801"), "philips_hue_915005987801"),
    (DeviceIdentity("Signify Netherlands B.V.", model_id="LCX027"), "philips_hue_929004582003"),
    (DeviceIdentity("Signify Netherlands B.V.", "1746630P7"), "philips_hue_1746630p7"),
    # TP-Link Tapo (python-kasa model)
    (DeviceIdentity("TP-Link", "L430C"), "tplink_tapo_l430c"),
    (DeviceIdentity("TP-Link", "L630"), "tplink_tapo_l630"),
    # Shelly
    (DeviceIdentity("Shelly", "S3BL-C010007AEU"), "shelly_s3bl_c010007aeu"),
    # Paulmann (Zigbee2MQTT) and tint
    (
        DeviceIdentity("Paulmann Licht GmbH", "Smart Home Zigbee LED bulb (291.45)"),
        "paulmann_29145",
    ),
    (DeviceIdentity("MLI", "Candle white+color"), "mueller_licht_45730"),
    (DeviceIdentity("MLI", "GU10 white+color"), "mueller_licht_45723"),
    # Nanoleaf and LIFX
    (DeviceIdentity("Nanoleaf", "NL47"), "nanoleaf_nl47"),
    (DeviceIdentity("Nanoleaf", "NL59"), "nanoleaf_nl59"),
    (DeviceIdentity("LIFX", "LIFX Candle C Intl"), "lifx_lcce14in"),
]

AMBIGUOUS_V4 = [
    # one identifier, several products: the user chooses
    (DeviceIdentity("TP-Link", "L535"), {"tplink_tapo_l535e_eu", "tplink_tapo_l535e_us"}),
    (DeviceIdentity("Shelly", "SHVIN-1"), {"shelly_shvin_1_g125", "shelly_shvin_1_st64"}),
    (DeviceIdentity("MLI", "Desk lamp"), {"mueller_licht_dalia", "mueller_licht_nolia"}),
    (DeviceIdentity("Nanoleaf", "NL69"), {"nanoleaf_nl69_65", "nanoleaf_nl69_85"}),
    (DeviceIdentity("LIFX", "LIFX Candle C"), {"lifx_lcce12us", "lifx_lcce14in"}),
]

NOT_IDENTIFIED_V4 = [
    # identifiers also reported by products that are not in the library: never a wrong model
    DeviceIdentity("Paulmann Licht GmbH", "RGBWW"),
    DeviceIdentity("MLI", "Bulb white+color"),
    DeviceIdentity("MLI", "tint-ExtendedColor"),
    DeviceIdentity("TP-Link", "L920"),
    DeviceIdentity("TP-Link", "L930"),
    DeviceIdentity("Shelly", "SHBDUO-1"),
    DeviceIdentity("LIFX", "LIFX A21"),
    DeviceIdentity("Nanoleaf", "NL81"),
]


@pytest.mark.parametrize(("identity", "expected"), EXACT_V4)
def test_v4_exact_identifiers(identity: DeviceIdentity, expected: str) -> None:
    result = CATALOG.match(identity)
    assert result.status is MatchStatus.EXACT and result.best == expected


@pytest.mark.parametrize(("identity", "expected"), AMBIGUOUS_V4)
def test_v4_shared_identifiers_are_ambiguous(identity: DeviceIdentity, expected: set) -> None:
    result = CATALOG.match(identity)
    assert result.status is MatchStatus.AMBIGUOUS
    assert {c.key for c in result.candidates} == expected


@pytest.mark.parametrize("identity", NOT_IDENTIFIED_V4)
def test_v4_unsafe_identifiers_are_not_used(identity: DeviceIdentity) -> None:
    assert CATALOG.match(identity).status is MatchStatus.UNKNOWN


def test_v4_variants_are_not_extrapolated() -> None:
    """Values published once for several lengths / sizes are not given to each of them."""
    for key in ("aqara_ls_l05", "aqara_ls_l06", "aqara_ls_l07"):
        fields = CATALOG.models[key].fields()
        assert "lumens" not in fields and "watts" not in fields
        assert fields["ct_max_k"].value == 9000  # length-independent value kept
    # LIFX E14 candle: no lumens copied from the US E12 candle
    assert "lumens" not in CATALOG.models["lifx_lcce14in"].fields()


def test_catalog_documentation_is_up_to_date() -> None:
    """docs/CATALOG.md is generated from the library (python3 scripts/catalog_doc.py)."""
    import importlib.util

    root = Path(__file__).parents[1]
    spec = importlib.util.spec_from_file_location("catalog_doc", root / "scripts/catalog_doc.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    expected = module.render(RAW)
    assert (root / "docs/CATALOG.md").read_text(encoding="utf-8") == expected


# Kelvin ranges taken from zigbee2mqtt.io before the "community sources for identifiers only"
# rule (library v4); to be replaced when IKEA publishes them. No other model may be added here.
COMMUNITY_PHOTOMETRY_DEBT = {
    "ikea_led1924g9",
    "ikea_led1925g6",
    "ikea_led2111g6",
    "ikea_led2110r3",
    "ikea_led1545g12",
}


def test_photometry_never_from_community_sources() -> None:
    for model in CATALOG.models.values():
        for name in ("lumens", "watts", "ct_min_k", "ct_max_k"):
            value = model.fields().get(name)
            if value is not None and value.confidence is Confidence.COMMUNITY:
                assert model.key in COMMUNITY_PHOTOMETRY_DEBT, (model.key, name)
