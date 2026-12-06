"""Tests for the Battery Notes config and options flows."""

from types import MappingProxyType

import pytest
from custom_components.battery_notes.config_flow import calc_config_attributes
from custom_components.battery_notes.const import (
    CONF_ADVANCED_SETTINGS,
    CONF_AUTO_REPLACE_BATTERY,
    CONF_BATTERY_LOW_THRESHOLD,
    CONF_BATTERY_LOW_THRESHOLD_GROUP,
    CONF_BATTERY_LOW_THRESHOLD_GROUPS,
    CONF_DEFAULT_BATTERY_INCREASE_THRESHOLD,
    CONF_DEFAULT_BATTERY_LOW_THRESHOLD,
    CONF_ENABLE_AUTODISCOVERY,
    CONF_ENABLE_REPLACED,
    CONF_HIDE_BATTERY,
    CONF_HIDE_BATTERY_LOW,
    CONF_ROUND_BATTERY,
    CONF_SHOW_ALL_DEVICES,
    CONF_SOURCE_ENTITY_ID,
    CONF_USER_LIBRARY,
    DOMAIN,
    SUBENTRY_BATTERY_NOTE,
)
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    get_schema_suggested_value,
)

from homeassistant.config_entries import SOURCE_USER, ConfigFlowResult, ConfigSubentry
from homeassistant.const import CONF_NAME
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType


async def _open_options_step(
    hass: HomeAssistant, config_entry: MockConfigEntry, step: str
) -> ConfigFlowResult:
    """Open a selected step in the integration options menu."""
    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    assert result["type"] is FlowResultType.MENU
    return await hass.config_entries.options.async_configure(
        result["flow_id"], user_input={"next_step_id": step}
    )


@pytest.mark.usefixtures("mock_setup_entry")
async def test_user_flow(hass: HomeAssistant) -> None:
    """Test confirmation creates an entry with the default options."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] is None
    assert result["data_schema"] is None
    assert result["description_placeholders"] == {
        "documentation_url": "https://andrew-codechimp.github.io/HA-Battery-Notes/"
    }

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Battery Notes"
    assert result["data"] == {}
    assert result["options"] == {
        CONF_SHOW_ALL_DEVICES: False,
        CONF_HIDE_BATTERY: False,
        CONF_ROUND_BATTERY: False,
        CONF_DEFAULT_BATTERY_LOW_THRESHOLD: 10,
        CONF_DEFAULT_BATTERY_INCREASE_THRESHOLD: 25,
        CONF_AUTO_REPLACE_BATTERY: False,
        CONF_ADVANCED_SETTINGS: {
            CONF_ENABLE_AUTODISCOVERY: True,
            CONF_ENABLE_REPLACED: True,
            CONF_HIDE_BATTERY_LOW: False,
            CONF_USER_LIBRARY: "",
        },
    }


async def test_user_already_configured(hass: HomeAssistant) -> None:
    """Test an existing entry prevents a second user flow."""
    MockConfigEntry(domain=DOMAIN, title="Renamed Battery Notes", data={}).add_to_hass(
        hass
    )

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.parametrize(
    "mock_config_entry", [{CONF_AUTO_REPLACE_BATTERY: True}], indirect=True
)
async def test_options_suggested_values(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test saved options are suggested in the form and advanced settings."""
    mock_config_entry.add_to_hass(hass)

    result = await _open_options_step(hass, mock_config_entry, "settings")

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "settings"
    assert result["errors"] is None

    schema = result["data_schema"].schema.copy()
    advanced_schema = schema.pop(CONF_ADVANCED_SETTINGS).schema.schema
    expected_options = dict(mock_config_entry.options)
    expected_advanced_options = expected_options.pop(CONF_ADVANCED_SETTINGS)

    assert {
        key.schema: key.description["suggested_value"] for key in schema
    } == expected_options
    assert {
        key.schema: key.description["suggested_value"] for key in advanced_schema
    } == expected_advanced_options


async def test_options_auto_replace_default(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test the default for an existing entry without an auto-replace option."""
    mock_config_entry.add_to_hass(hass)
    options = dict(mock_config_entry.options)
    assert CONF_AUTO_REPLACE_BATTERY not in options

    result = await _open_options_step(hass, mock_config_entry, "settings")
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "settings"
    assert CONF_AUTO_REPLACE_BATTERY in result["data_schema"].schema

    result = await hass.config_entries.options.async_configure(
        result["flow_id"], user_input=options
    )
    await hass.async_block_till_done()

    expected_options = {**options, CONF_AUTO_REPLACE_BATTERY: False}
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == expected_options
    assert mock_config_entry.options == expected_options


@pytest.mark.parametrize(
    ("enabled", "thresholds", "user_library"),
    [
        pytest.param(True, (0, 99), "custom_battery_library.json", id="enable"),
        pytest.param(False, (99, 0), "", id="disable"),
    ],
)
async def test_options(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    enabled: bool,
    thresholds: tuple[int, int],
    user_library: str,
) -> None:
    """Test updating all options while preserving the entry title and data."""
    low_threshold, increase_threshold = thresholds
    mock_config_entry.add_to_hass(hass)
    initial_options = {
        CONF_SHOW_ALL_DEVICES: not enabled,
        CONF_HIDE_BATTERY: not enabled,
        CONF_ROUND_BATTERY: not enabled,
        CONF_DEFAULT_BATTERY_LOW_THRESHOLD: 10,
        CONF_DEFAULT_BATTERY_INCREASE_THRESHOLD: 25,
        CONF_AUTO_REPLACE_BATTERY: not enabled,
        CONF_ADVANCED_SETTINGS: {
            CONF_ENABLE_AUTODISCOVERY: not enabled,
            CONF_ENABLE_REPLACED: not enabled,
            CONF_HIDE_BATTERY_LOW: not enabled,
            CONF_USER_LIBRARY: "previous_library.json",
        },
    }
    hass.config_entries.async_update_entry(mock_config_entry, options=initial_options)

    result = await _open_options_step(hass, mock_config_entry, "settings")
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "settings"

    options = {
        CONF_SHOW_ALL_DEVICES: enabled,
        CONF_HIDE_BATTERY: enabled,
        CONF_ROUND_BATTERY: enabled,
        CONF_DEFAULT_BATTERY_LOW_THRESHOLD: low_threshold,
        CONF_DEFAULT_BATTERY_INCREASE_THRESHOLD: increase_threshold,
        CONF_AUTO_REPLACE_BATTERY: enabled,
        CONF_ADVANCED_SETTINGS: {
            CONF_ENABLE_AUTODISCOVERY: enabled,
            CONF_ENABLE_REPLACED: enabled,
            CONF_HIDE_BATTERY_LOW: enabled,
            CONF_USER_LIBRARY: user_library,
        },
    }
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], user_input=options
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == options
    assert mock_config_entry.options == options
    assert mock_config_entry.title == "Battery Notes"
    assert mock_config_entry.data == {}


async def test_user_already_configured_on_confirm(hass: HomeAssistant) -> None:
    """Test an entry added while the form is open prevents a duplicate."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    MockConfigEntry(domain=DOMAIN, data={}).add_to_hass(hass)

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_create_threshold_group(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test a named threshold group is saved in integration options."""
    mock_config_entry.add_to_hass(hass)
    result = await _open_options_step(hass, mock_config_entry, "threshold_groups")
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={"threshold_group_action": "__create_group__"},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "threshold_group_edit"

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            "group_name": "Door sensors",
            "group_threshold": 22,
            "group_increase_threshold": 0,
        },
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    groups = result["data"][CONF_BATTERY_LOW_THRESHOLD_GROUPS]
    assert len(groups) == 1
    assert next(iter(groups.values())) == {
        "name": "Door sensors",
        "threshold": 22,
        "increase_threshold": 0,
    }


async def test_edit_threshold_group(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test changing a group's threshold preserves its name and identifier."""
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry,
        options={
            **mock_config_entry.options,
            CONF_BATTERY_LOW_THRESHOLD_GROUPS: {
                "door-sensors": {
                    "name": "Door sensors",
                    "threshold": 22,
                    "increase_threshold": 42,
                }
            },
        },
    )
    result = await _open_options_step(hass, mock_config_entry, "threshold_groups")
    schema = result["data_schema"].schema
    action_selector = next(
        value for key, value in schema.items() if key.schema == "threshold_group_action"
    )
    assert action_selector.config["translation_key"] == "threshold_group_action"
    assert all(isinstance(option, dict) for option in action_selector.config["options"])

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={"threshold_group_action": "door-sensors"},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "threshold_group_edit"

    schema = result["data_schema"].schema
    suggested_values = {
        key.schema: get_schema_suggested_value(schema, key) for key in schema
    }
    assert {
        "group_name": suggested_values["group_name"],
        "group_threshold": suggested_values["group_threshold"],
        "group_increase_threshold": suggested_values["group_increase_threshold"],
    } == {
        "group_name": "Door sensors",
        "group_threshold": 22,
        "group_increase_threshold": 42,
    }

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            "group_name": "Door sensors",
            "group_threshold": 31,
            "group_increase_threshold": 51,
        },
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_BATTERY_LOW_THRESHOLD_GROUPS] == {
        "door-sensors": {
            "name": "Door sensors",
            "threshold": 31,
            "increase_threshold": 51,
        }
    }


async def test_delete_threshold_group_clears_note_assignments(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test deleting a group clears its assignments without changing thresholds."""
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry,
        options={
            **mock_config_entry.options,
            CONF_BATTERY_LOW_THRESHOLD_GROUPS: {
                "door-sensors": {"name": "Door sensors", "threshold": 22}
            },
        },
    )
    subentry = ConfigSubentry(
        data=MappingProxyType(
            {
                CONF_BATTERY_LOW_THRESHOLD: 17,
                CONF_BATTERY_LOW_THRESHOLD_GROUP: "door-sensors",
            }
        ),
        subentry_id="note",
        subentry_type=SUBENTRY_BATTERY_NOTE,
        title="Front door",
        unique_id="note",
    )
    hass.config_entries.async_add_subentry(mock_config_entry, subentry)
    result = await _open_options_step(hass, mock_config_entry, "threshold_groups")

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={"threshold_group_action": "door-sensors"},
    )
    assert result["type"] is FlowResultType.FORM

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={"delete_group": True},
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_BATTERY_LOW_THRESHOLD_GROUPS] == {}
    assert mock_config_entry.subentries["note"].data == {
        CONF_BATTERY_LOW_THRESHOLD: 17,
    }


async def test_bulk_update_selected_battery_notes(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test bulk update changes selected notes only and supports group assignment."""
    mock_config_entry.add_to_hass(hass)
    groups = {"door-sensors": {"name": "Door sensors", "threshold": 22}}
    hass.config_entries.async_update_entry(
        mock_config_entry,
        options={
            **mock_config_entry.options,
            CONF_BATTERY_LOW_THRESHOLD_GROUPS: groups,
        },
    )
    selected = ConfigSubentry(
        data=MappingProxyType({CONF_BATTERY_LOW_THRESHOLD: 0}),
        subentry_id="selected",
        subentry_type=SUBENTRY_BATTERY_NOTE,
        title="Front door",
        unique_id="selected",
    )
    untouched = ConfigSubentry(
        data=MappingProxyType({CONF_BATTERY_LOW_THRESHOLD: 8}),
        subentry_id="untouched",
        subentry_type=SUBENTRY_BATTERY_NOTE,
        title="Back door",
        unique_id="untouched",
    )
    hass.config_entries.async_add_subentry(mock_config_entry, selected)
    hass.config_entries.async_add_subentry(mock_config_entry, untouched)

    result = await _open_options_step(hass, mock_config_entry, "bulk_update")
    assert result["type"] is FlowResultType.FORM

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            "subentries": ["selected"],
            CONF_BATTERY_LOW_THRESHOLD: 17,
            "group_action": "__assign__",
            CONF_BATTERY_LOW_THRESHOLD_GROUP: "door-sensors",
        },
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert mock_config_entry.subentries["selected"].data == {
        CONF_BATTERY_LOW_THRESHOLD: 17,
        CONF_BATTERY_LOW_THRESHOLD_GROUP: "door-sensors",
    }
    assert mock_config_entry.subentries["untouched"].data == {
        CONF_BATTERY_LOW_THRESHOLD: 8,
    }


async def test_bulk_group_assignment_preserves_individual_threshold(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test assigning a group without changing the note's individual threshold."""
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry,
        options={
            **mock_config_entry.options,
            CONF_BATTERY_LOW_THRESHOLD_GROUPS: {
                "door-sensors": {"name": "Door sensors", "threshold": 22}
            },
        },
    )
    subentry = ConfigSubentry(
        data=MappingProxyType({CONF_BATTERY_LOW_THRESHOLD: 17}),
        subentry_id="selected",
        subentry_type=SUBENTRY_BATTERY_NOTE,
        title="Front door",
        unique_id="selected",
    )
    hass.config_entries.async_add_subentry(mock_config_entry, subentry)

    result = await _open_options_step(hass, mock_config_entry, "bulk_update")
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            "subentries": ["selected"],
            "group_action": "__assign__",
            CONF_BATTERY_LOW_THRESHOLD_GROUP: "door-sensors",
        },
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert mock_config_entry.subentries["selected"].data == {
        CONF_BATTERY_LOW_THRESHOLD: 17,
        CONF_BATTERY_LOW_THRESHOLD_GROUP: "door-sensors",
    }


def test_unregistered_entity_attributes(hass: HomeAssistant) -> None:
    """Test the object ID identifies an unregistered entity with a supplied title."""
    assert calc_config_attributes(
        hass,
        {
            CONF_SOURCE_ENTITY_ID: "sensor.unregistered_battery",
            CONF_NAME: "Unregistered battery",
        },
    ) == ("bn_unregistered_battery", "Unregistered battery")
