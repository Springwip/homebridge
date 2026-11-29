"""Fixtures for Adaptive HomeKit Bridge tests."""

from __future__ import annotations

from collections.abc import Generator
from unittest.mock import AsyncMock, patch

import pytest


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations: None) -> None:
    """Allow loading custom_components/ in every test."""


@pytest.fixture(autouse=True)
def mock_zeroconf_instance(mock_async_zeroconf) -> None:
    """Never touch the real network for mDNS."""


@pytest.fixture(autouse=True)
def mock_hap_server() -> Generator[None]:
    """Do not open the HAP TCP server; everything else runs for real."""
    with (
        patch("pyhap.accessory_driver.AccessoryDriver.async_start", AsyncMock()),
        patch("pyhap.accessory_driver.AccessoryDriver.async_stop", AsyncMock()),
        patch("pyhap.accessory_driver.AccessoryDriver.persist"),
    ):
        yield


@pytest.fixture(autouse=True)
def mock_port_check() -> Generator[None]:
    """The config flow probes the port; pretend it is free."""
    with patch("custom_components.adaptive_homekit.config_flow._port_available", return_value=True):
        yield
