"""Tests for migrating legacy Battery Notes config entries."""

import pytest
from custom_components.battery_notes.const import (
    CONF_ADVANCED_SETTINGS,
    CONF_BATTERY_QUANTITY,
    CONF_BATTERY_TYPE,
    CONF_ENABLE_REPLACED,
    CONF_ENABLE_REPLACED_BUTTON,
    CONF_ENABLE_REPLACED_SENSOR,
    DOMAIN,
    SUBENTRY_BATTERY_NOTE,
)
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.const import CONF_DEVICE_ID
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.setup import async_setup_component

pytestmark = pytest.mark.usefixtures("mock_library_updater", "_mock_library_file")


@pytest.mark.parametrize(
    ("version", "battery_type", "expected"),
    [
        pytest.param(1, "2x AA", ("AA", 2), id="v1-quantity-and-type"),
        pytest.param(1, "CR2032", ("CR2032", 1), id="v1-type-only"),
        pytest.param(
            1, "2x Rechargeable cell", ("2x Rechargeable cell", 1), id="v1-unsplittable"
        ),
        pytest.param(2, "AAA", ("AAA", 3), id="v2"),
    ],
)
async def test_migrate_legacy_entry(
    hass: HomeAssistant,
    battery_note_device: dr.DeviceEntry,
    version: int,
    battery_type: str,
    expected: tuple[str, int],
) -> None:
    """Test legacy per-device entries become battery note subentries."""
    data = {CONF_DEVICE_ID: battery_note_device.id, CONF_BATTERY_TYPE: battery_type}
    if version == 2:
        data[CONF_BATTERY_QUANTITY] = 3
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=version,
        title="Door sensor",
        unique_id=f"bn_{battery_note_device.id}",
        data=data,
    )
    entry.add_to_hass(hass)
    device_registry = dr.async_get(hass)
    helper_device = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers=battery_note_device.identifiers,
    )

    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()

    entries = hass.config_entries.async_entries(DOMAIN)
    assert len(entries) == 1
    assert entries[0].version == 6
    subentries = list(entries[0].get_subentries_of_type(SUBENTRY_BATTERY_NOTE))
    assert len(subentries) == 1
    assert subentries[0].unique_id == f"bn_{battery_note_device.id}"
    assert (
        subentries[0].data[CONF_BATTERY_TYPE],
        subentries[0].data[CONF_BATTERY_QUANTITY],
    ) == expected
    assert CONF_ADVANCED_SETTINGS in subentries[0].data
    assert device_registry.async_get(helper_device.id) is None
    assert device_registry.async_get(battery_note_device.id) is not None


@pytest.mark.parametrize(
    ("legacy_options", "expected"),
    [
        pytest.param({CONF_ENABLE_REPLACED: True}, (True, True), id="enabled"),
        pytest.param({CONF_ENABLE_REPLACED: False}, (False, False), id="disabled"),
        pytest.param({}, (True, True), id="missing"),
        pytest.param(
            {CONF_ENABLE_REPLACED_BUTTON: True, CONF_ENABLE_REPLACED_SENSOR: False},
            (True, False),
            id="already-split",
        ),
    ],
)
async def test_migrate_replacement_preferences(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    legacy_options: dict[str, bool],
    expected: tuple[bool, bool],
) -> None:
    """Test v5 options migrate without changing other preferences."""
    mock_config_entry.add_to_hass(hass)
    options = dict(mock_config_entry.options)
    advanced_settings = options[CONF_ADVANCED_SETTINGS].copy()
    advanced_settings.pop(CONF_ENABLE_REPLACED_BUTTON)
    advanced_settings.pop(CONF_ENABLE_REPLACED_SENSOR)
    hass.config_entries.async_update_entry(
        mock_config_entry,
        version=5,
        options={
            **options,
            CONF_ADVANCED_SETTINGS: {**advanced_settings, **legacy_options},
        },
    )

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    button_enabled, sensor_enabled = expected
    assert mock_config_entry.version == 6
    assert mock_config_entry.options == {
        **options,
        CONF_ADVANCED_SETTINGS: {
            **advanced_settings,
            CONF_ENABLE_REPLACED_BUTTON: button_enabled,
            CONF_ENABLE_REPLACED_SENSOR: sensor_enabled,
        },
    }
