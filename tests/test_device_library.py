"""Device Intelligence inside Home Assistant: identification, library, privacy."""

from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

from freezegun.api import FrozenDateTimeFactory
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from custom_components.adaptive_homekit import device_library as dl
from custom_components.adaptive_homekit.catalog import MatchStatus
from custom_components.adaptive_homekit.device_library import LIBRARY_URL, get_library
from custom_components.adaptive_homekit.hardware import UNKNOWN_MARK, Confidence

from .common import HUE_COLOR, HUE_WHITE_AMBIANCE, FakeLights, setup_bridge
from .test_adaptive_brightness import ab
from .test_hardware_catalog import LIBRARY

PARIS = ZoneInfo("Europe/Paris")


@pytest.fixture(autouse=True)
def test_library(tmp_path: Path):
    """Use the small test library instead of the bundled one."""
    path = tmp_path / "library.json"
    path.write_text(json.dumps(LIBRARY))
    with patch.object(dl, "BUNDLED_LIBRARY", path):
        yield


@pytest.fixture
def lights(hass: HomeAssistant) -> FakeLights:
    fake = FakeLights(hass)
    fake.register()
    return fake


def register(hass, entity_id, platform, manufacturer, model, model_id=None, unique=None):
    """Create the device + entity registry entries of a light."""
    entry = MockConfigEntry(domain=platform)
    entry.add_to_hass(hass)
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(platform, unique or entity_id)},
        manufacturer=manufacturer,
        model=model,
        model_id=model_id,
        sw_version="1.2.3",
        serial_number="SECRET-SERIAL-123",
    )
    er.async_get(hass).async_get_or_create(
        "light",
        platform,
        unique or entity_id,
        suggested_object_id=entity_id.split(".")[1],
        device_id=device.id,
    )
    return device


async def _bridge(hass, lights, *entity_ids, config=None, attrs=HUE_WHITE_AMBIANCE):
    for entity_id in entity_ids:
        lights.add(
            entity_id,
            attrs,
            state="on",
            brightness=128,
            color_mode="color_temp",
            color_temp_kelvin=3000,
        )
    return await setup_bridge(hass, list(entity_ids), adaptive_brightness=config or ab())


async def test_identification_across_integrations(hass, lights) -> None:
    register(hass, "light.hue", "hue", "Signify Netherlands B.V.", "Hue color lamp", "LCA001")
    register(hass, "light.zha", "zha", "IKEA of Sweden", "TRADFRI bulb E27 WS globe 806lm")
    register(hass, "light.z2m", "mqtt", "IKEA", "TRADFRI bulb E27 1055 lm (LED2102G3)", "LED2102G3")
    register(hass, "light.govee", "govee_light_local", "Govee", "H6008")
    register(hass, "light.unknown", "zha", "IKEA of Sweden", "STOFTMOLN ceiling")
    await _bridge(
        hass, lights, "light.hue", "light.zha", "light.z2m", "light.govee", "light.unknown"
    )
    library = get_library(hass)
    expect = {
        "light.hue": "hue_lca001",
        "light.zha": "ikea_led2101g4",
        "light.z2m": "ikea_led2102g3",  # similar range, different reference
        "light.govee": "govee_h6008",
    }
    for entity_id, key in expect.items():
        info = library.hardware(entity_id)
        assert info.match.status is MatchStatus.EXACT, entity_id
        assert info.model.key == key and info.model_source == "automatic"
    unknown = library.hardware("light.unknown")
    assert unknown.match.status is MatchStatus.UNKNOWN and unknown.model is None
    # still described by what Home Assistant reports
    assert unknown.profile.get("manufacturer") == "IKEA of Sweden"
    assert unknown.profile.get("technology") == "Zigbee (ZHA)"
    assert unknown.profile.lumens is None  # never invented


async def test_reported_and_documented_values_with_sources(hass, lights) -> None:
    register(hass, "light.hue", "hue", "Signify Netherlands B.V.", "Hue color lamp", "LCA001")
    await _bridge(hass, lights, "light.hue", attrs=HUE_COLOR)
    profile = get_library(hass).hardware("light.hue").profile
    assert profile.get("sw_version") == "1.2.3"
    assert profile.confidence("color_modes") is Confidence.REPORTED
    assert profile.get("supports_transition") is True
    assert profile.lumens == 806 and profile.confidence("lumens") is Confidence.OFFICIAL
    assert profile.values["lumens"].source.startswith("https://www.philips-hue.com/")
    # contradictory sources: HA reports 2000-6535 K, documentation 2000-6500 K → same;
    # the maximum differs by 35 K (within tolerance): no conflict
    assert profile.conflicts == []


async def test_conflicting_sources_are_shown(hass, lights) -> None:
    register(hass, "light.hue", "hue", "Signify Netherlands B.V.", "Hue color lamp", "LCA001")
    await _bridge(hass, lights, "light.hue")  # reports 2202-6535 K
    profile = get_library(hass).hardware("light.hue").profile
    conflict = {c.field: c for c in profile.conflicts}
    assert "ct_min_k" in conflict
    assert profile.get("ct_min_k") == 2202  # what the device accepts is used
    assert conflict["ct_min_k"].other.value == 2000


async def test_same_model_shared_and_ambiguous_choice(hass, lights) -> None:
    register(
        hass, "light.a", "zha", "IKEA of Sweden", "TRADFRI bulb E27 WS globe 806lm", unique="a"
    )
    register(
        hass, "light.b", "zha", "IKEA of Sweden", "TRADFRI bulb E27 WS globe 806lm", unique="b"
    )
    register(hass, "light.c", "hue", "Signify Netherlands B.V.", "Hue color lamp", unique="c")
    await _bridge(hass, lights, "light.a", "light.b", "light.c")
    library = get_library(hass)
    a, b = library.hardware("light.a"), library.hardware("light.b")
    assert a.model is b.model  # one library entry for both bulbs
    ambiguous = library.hardware("light.c")
    assert ambiguous.match.status is MatchStatus.AMBIGUOUS and ambiguous.model is None
    assert {c.key for c in ambiguous.match.candidates} == {"hue_lca001", "hue_lca003"}
    library.set_model("light.c", "hue_lca003")
    chosen = library.hardware("light.c")
    assert chosen.model.key == "hue_lca003" and chosen.model_source == "user"
    with pytest.raises(KeyError):
        library.set_model("light.c", "not_a_model")
    library.reset_model("light.c")
    assert library.hardware("light.c").model is None


async def test_manual_corrections_unknown_and_validation(hass, lights) -> None:
    register(hass, "light.a", "zha", "IKEA of Sweden", "TRADFRI bulb E27 WS globe 806lm")
    await _bridge(hass, lights, "light.a")
    library = get_library(hass)
    library.set_override("light.a", "lumens", 750)
    library.set_override("light.a", "watts", UNKNOWN_MARK)
    library.validate("light.a")
    info = library.hardware("light.a")
    assert info.profile.lumens == 750 and info.profile.confidence("lumens") is Confidence.USER
    assert info.profile.confidence("watts") is Confidence.UNKNOWN
    assert info.validated
    library.set_override("light.a", "lumens", None)  # back to the documented value
    assert library.hardware("light.a").profile.lumens == 806
    with pytest.raises(KeyError):
        library.set_override("light.a", "model", "x")  # identity is not editable


async def test_decisions_survive_restart(hass, lights, hass_storage) -> None:
    register(hass, "light.c", "hue", "Signify Netherlands B.V.", "Hue color lamp")
    entry = await _bridge(hass, lights, "light.c")
    library = get_library(hass)
    library.set_model("light.c", "hue_lca003")
    library.set_override("light.c", "lumens", 790)
    await hass.async_block_till_done()
    await library._store.async_save(library.data)
    reloaded = dl.DeviceLibrary(hass)
    await reloaded.async_load()
    info = reloaded.hardware("light.c")
    assert info.model.key == "hue_lca003" and info.profile.lumens == 790
    assert entry.state.name == "LOADED"


async def test_hardware_independent_from_profiles(hass, lights) -> None:
    register(hass, "light.a", "zha", "IKEA of Sweden", "TRADFRI bulb E27 WS globe 806lm")
    entry = await _bridge(hass, lights, "light.a")
    before = get_library(hass).hardware("light.a").profile.as_dict()
    hass.config_entries.async_update_entry(
        entry,
        options={
            **entry.options,
            "adaptive_brightness": ab(
                rooms={"x": {"min_brightness": 40}}, lights={"light.a": {"max_brightness": 50}}
            ),
        },
    )
    await hass.async_block_till_done()
    assert get_library(hass).hardware("light.a").profile.as_dict() == before


async def test_calibration_uses_library_lumens(
    hass, lights, freezer: FrozenDateTimeFactory
) -> None:
    await hass.config.async_set_time_zone("Europe/Paris")
    freezer.move_to(datetime(2026, 11, 30, 20, 0, tzinfo=PARIS))
    register(hass, "light.small", "zha", "IKEA of Sweden", "TRADFRI bulb E27 WS globe 806lm")
    register(hass, "light.big", "zha", "IKEA of Sweden", "TRADFRI bulb E27 WS globe 1055lm")
    register(hass, "light.unknown", "zha", "IKEA of Sweden", "STOFTMOLN")
    config = ab(curve=[["00:00", 50]], calibration=True, reference_lumens=806)
    entry = await _bridge(hass, lights, "light.small", "light.big", "light.unknown", config=config)
    status = {e: a.brightness.status() for e, a in entry.runtime_data.accessories.items()}
    assert status["light.small"]["target"] == 50  # 403 lm of 806 lm
    assert status["light.big"]["target"] == 38  # 403 lm of 1055 lm
    assert status["light.small"]["estimated_lumens"] == 403
    assert "linear dimming approximation" in status["light.big"]["calibration_notes"]
    assert status["light.unknown"]["target"] == 50  # no data: not calibrated
    assert status["light.unknown"]["estimated_lumens"] is None


# ------------------------------------------------------------ online library


@pytest.mark.real_library_download
async def test_online_refresh_is_privacy_safe(
    hass, lights, aioclient_mock: AiohttpClientMocker
) -> None:
    newer = {**LIBRARY, "version": 99}
    newer["manufacturers"] = [
        *LIBRARY["manufacturers"],
        {
            "manufacturer_key": "ikea",
            "manufacturer": "IKEA",
            "models": [
                {"key": "ikea_stoftmoln", "name": "STOFTMOLN", "ha_identifiers": ["STOFTMOLN"]}
            ],
        },
    ]
    aioclient_mock.get(LIBRARY_URL, json=newer)
    register(hass, "light.x", "zha", "IKEA of Sweden", "STOFTMOLN")
    await _bridge(hass, lights, "light.x")
    library = get_library(hass)
    assert await library.async_refresh(force=True) == "updated"
    assert library.hardware("light.x").model.key == "ikea_stoftmoln"
    # exactly one request: the static file, without any parameter or identifier
    assert aioclient_mock.call_count == 1
    _method, url, data, headers = aioclient_mock.mock_calls[0]
    assert str(url) == LIBRARY_URL and not url.query
    assert data is None
    sent = f"{url}{data}{headers}"
    for private in ("STOFTMOLN", "light.x", "SECRET-SERIAL", "IKEA of Sweden"):
        assert private not in sent
    assert await library.async_refresh() == "fresh"  # cached for a week


@pytest.mark.real_library_download
async def test_offline_and_disabled(hass, lights, aioclient_mock: AiohttpClientMocker) -> None:
    aioclient_mock.get(LIBRARY_URL, exc=TimeoutError())
    register(hass, "light.a", "zha", "IKEA of Sweden", "TRADFRI bulb E27 WS globe 806lm")
    await _bridge(hass, lights, "light.a")
    library = get_library(hass)
    assert await library.async_refresh(force=True) == "failed"
    assert library.hardware("light.a").model.key == "ikea_led2101g4"  # bundled library
    library.set_online(False)
    calls = aioclient_mock.call_count
    assert await library.async_refresh(force=True) == "disabled"
    assert aioclient_mock.call_count == calls  # nothing sent


@pytest.mark.real_library_download
async def test_invalid_download_is_ignored(hass, lights, aioclient_mock) -> None:
    aioclient_mock.get(LIBRARY_URL, text="<html>not json</html>")
    await _bridge(hass, lights, "light.a")
    assert await get_library(hass).async_refresh(force=True) == "failed"


async def test_refresh_only_when_needed(hass, lights) -> None:
    register(hass, "light.a", "zha", "IKEA of Sweden", "TRADFRI bulb E27 WS globe 806lm")
    with patch.object(dl.DeviceLibrary, "async_refresh") as refresh:
        await _bridge(hass, lights, "light.a")  # identified: no download
    refresh.assert_not_called()


async def test_light_group_identified_from_its_members(hass, lights) -> None:
    """A light group (no device of its own) takes the model shared by its members."""
    members = [f"light.k{i}" for i in range(4)]
    for entity_id in members:
        register(hass, entity_id, "zha", "IKEA of Sweden", "TRADFRI bulb E27 WS globe 806lm")
        lights.add(entity_id, HUE_WHITE_AMBIANCE, state="on")
    lights.add("light.kitchen", HUE_WHITE_AMBIANCE, state="on")
    attrs = dict(hass.states.get("light.kitchen").attributes)
    hass.states.async_set("light.kitchen", "on", {**attrs, "entity_id": members})
    await setup_bridge(hass, ["light.kitchen"])
    library = get_library(hass)
    info = library.hardware("light.kitchen")
    assert info.model_source == "group" and info.group_members == members
    assert info.model.key == library.hardware("light.k0").model.key
    assert info.profile.lumens == 806  # per bulb: each bulb gets the same percentage
    assert info.identity.manufacturer == "IKEA of Sweden"

    # A member identified as another model: the group is no longer identified.
    library.set_model("light.k3", "hue_lca001")
    mixed = library.hardware("light.kitchen")
    assert mixed.model is None and mixed.group_models["light.k3"] == "hue_lca001"

    # A member not identified at all.
    library.reset_model("light.k3")
    library.set_model("light.k2", None)
    partial = library.hardware("light.kitchen")
    assert partial.model is None and partial.group_models["light.k2"] is None

    # The user can still choose the group's model directly.
    library.set_model("light.kitchen", "hue_lca001")
    assert library.hardware("light.kitchen").model_source == "user"


class _ChunkedResponse:
    """A response delivered in small pieces, like a real network (gzip, chunked)."""

    status = 200

    def __init__(self, body: bytes) -> None:
        self._body = body
        self.content = self

    async def iter_chunked(self, _size: int):
        for start in range(0, len(self._body), 1000):
            yield self._body[start : start + 1000]

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc) -> None:
        return None


@pytest.mark.real_library_download
async def test_download_reads_the_whole_file_in_pieces(hass, lights) -> None:
    body = json.dumps({**LIBRARY, "version": 77}).encode()
    assert len(body) > 2000  # three pieces of 1000 bytes
    session = type("S", (), {"get": lambda self, *a, **k: _ChunkedResponse(body)})()
    await _bridge(hass, lights, "light.a")
    library = get_library(hass)
    with patch.object(dl, "async_get_clientsession", return_value=session):
        assert await library.async_refresh(force=True) == "updated"
    assert library.data["remote"]["version"] == 77 and library.last_refresh == ("updated", None)


@pytest.mark.real_library_download
async def test_requested_download_reports_its_result(hass, lights, aioclient_mock, caplog) -> None:
    aioclient_mock.get(LIBRARY_URL, status=404)
    entry = await _bridge(hass, lights, "light.a")
    result = await hass.config_entries.options.async_init(entry.entry_id)
    for step in ("devices", "device_settings"):
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {"next_step_id": step}
        )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"online": True, "refresh_now": True}
    )
    assert result["step_id"] == "device_settings"  # stays open with the result
    assert "HTTP 404" in result["description_placeholders"]["result"]
    assert any(r.levelname == "WARNING" and "HTTP 404" in r.message for r in caplog.records)
    aioclient_mock.clear_requests()
    aioclient_mock.get(LIBRARY_URL, json={**LIBRARY, "version": 5})
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"online": True, "refresh_now": True}
    )
    assert "✅" in result["description_placeholders"]["result"]
    assert "5" in result["description_placeholders"]["downloaded"]
