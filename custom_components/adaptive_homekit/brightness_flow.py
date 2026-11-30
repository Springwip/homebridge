# SPDX-License-Identifier: GPL-3.0-or-later
"""Adaptive Brightness section of the options flow.

The screens are split by subject; this class only assembles them:

* ``brightness_flow_base``   section menu and shared helpers (configuration, selectors,
  charts, texts)
* ``brightness_flow_global`` overview, global profile, hourly curve
* ``brightness_flow_rooms``  rooms
* ``brightness_flow_lights`` individual lights and functions
"""

from __future__ import annotations

from .brightness_flow_global import GlobalSteps
from .brightness_flow_lights import LightSteps
from .brightness_flow_rooms import RoomSteps


class BrightnessOptionsMixin(GlobalSteps, RoomSteps, LightSteps):
    """Steps of the Adaptive Brightness section (mixed into the OptionsFlow)."""
