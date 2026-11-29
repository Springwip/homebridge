"""Simulated Hue / Govee lights implemented as real LightEntity objects."""

from homeassistant.components.light import ColorMode, LightEntity, LightEntityFeature

LIGHTS = [
    ("ambiance", "Hue Ambiance", {ColorMode.COLOR_TEMP}, 2202, 6535, True),
    ("color", "Hue Color", {ColorMode.COLOR_TEMP, ColorMode.XY}, 2000, 6535, True),
    ("govee_rgb", "Govee RGB", {ColorMode.RGB}, None, None, False),
]


async def async_setup_platform(hass, config, async_add_entities, discovery_info=None):
    async_add_entities([FakeLight(*args) for args in LIGHTS])


class FakeLight(LightEntity):
    _attr_should_poll = False

    def __init__(self, key, name, modes, kmin, kmax, transition):
        self._attr_unique_id = f"fake_{key}"
        self._attr_name = name
        self._attr_supported_color_modes = modes
        self._attr_min_color_temp_kelvin = kmin or 2000
        self._attr_max_color_temp_kelvin = kmax or 6500
        self._attr_supported_features = (
            LightEntityFeature.TRANSITION if transition else LightEntityFeature(0)
        )
        self._attr_is_on = False
        self._attr_brightness = 128
        self._attr_color_mode = (
            ColorMode.COLOR_TEMP if ColorMode.COLOR_TEMP in modes else next(iter(modes))
        )
        self._attr_color_temp_kelvin = 3000 if ColorMode.COLOR_TEMP in modes else None
        self._attr_xy_color = (0.4, 0.4) if ColorMode.XY in modes else None
        self._attr_rgb_color = (255, 200, 150) if ColorMode.RGB in modes else None

    async def async_turn_on(self, **kwargs):
        self._attr_is_on = True
        if "brightness" in kwargs:
            self._attr_brightness = kwargs["brightness"]
        if "color_temp_kelvin" in kwargs:
            mired = round(1e6 / kwargs["color_temp_kelvin"])  # like Hue: stored in mired
            self._attr_color_temp_kelvin = round(1e6 / mired)
            self._attr_color_mode = ColorMode.COLOR_TEMP
        if "xy_color" in kwargs:
            self._attr_xy_color = kwargs["xy_color"]
            self._attr_color_mode = ColorMode.XY
        if "rgb_color" in kwargs:
            self._attr_rgb_color = kwargs["rgb_color"]
            self._attr_color_mode = ColorMode.RGB
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs):
        self._attr_is_on = False
        self.async_write_ha_state()
