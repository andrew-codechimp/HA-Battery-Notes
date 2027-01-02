"""Tests for loading device and entity battery note subentries."""

from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import timedelta
from types import MappingProxyType
from typing import Any
from unittest.mock import Mock, patch

import pytest
from custom_components.battery_notes.common import (
    composite_device_issue_id,
    missing_device_issue_id,
)
from custom_components.battery_notes.const import (
    CONF_ADVANCED_SETTINGS,
    CONF_BATTERY_INCREASE_THRESHOLD,
    CONF_BATTERY_LOW_TEMPLATE,
    CONF_BATTERY_LOW_THRESHOLD,
    CONF_BATTERY_PERCENTAGE_TEMPLATE,
    CONF_BATTERY_QUANTITY,
    CONF_BATTERY_TYPE,
    CONF_HIDE_BATTERY,
    CONF_NOTE,
    CONF_SOURCE_ENTITY_ID,
    DOMAIN,
    SUBENTRY_BATTERY_NOTE,
)
from custom_components.battery_notes.store import (
    DATA_REGISTRY,
    STORAGE_KEY,
)
from freezegun.api import FrozenDateTimeFactory
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
)
from syrupy.assertion import SnapshotAssertion
from syrupy.filters import props

from homeassistant.components.sensor import SensorDeviceClass
from homeassistant.config_entries import ConfigEntryState, ConfigSubentry
from homeassistant.const import (
    CONF_DEVICE_ID,
    EVENT_HOMEASSISTANT_START,
    PERCENTAGE,
    STATE_UNAVAILABLE,
    EntityStateAttribute,
)
from homeassistant.core import CoreState, HomeAssistant
from homeassistant.helpers import (
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)
from homeassistant.helpers.entity_platform import async_get_platforms
from homeassistant.helpers.event import async_track_template_result
from homeassistant.util import dt as dt_util

from . import setup_integration

pytestmark = pytest.mark.usefixtures("mock_library_updater", "_mock_library_file")


@pytest.fixture(autouse=True)
def freeze_setup_time(freezer: FrozenDateTimeFactory) -> None:
    """Keep source creation and battery-report timestamps stable in snapshots."""
    freezer.move_to("2026-01-01T12:00:00+00:00")


@pytest.fixture(
    params=[
        pytest.param("device", id="device"),
        pytest.param("entity", id="entity"),
        pytest.param("standalone-entity", id="standalone-entity"),
    ]
)
def note_source(request: pytest.FixtureRequest) -> str:
    """Select how the saved note identifies its source."""
    return request.param


@pytest.fixture
def source_config_entry(hass: HomeAssistant) -> MockConfigEntry:
    """Register the integration owning the mock source sensors."""
    entry = MockConfigEntry(domain="test")
    entry.add_to_hass(hass)
    return entry


@pytest.fixture
def source_device(
    device_registry: dr.DeviceRegistry, source_config_entry: MockConfigEntry
) -> dr.DeviceEntry:
    """Register a mock battery-powered device."""
    return device_registry.async_get_or_create(
        config_entry_id=source_config_entry.entry_id,
        identifiers={("test", "door-sensor")},
        name="Door sensor",
        manufacturer="Test Manufacturer",
        model="Door sensor",
    )


@pytest.fixture(
    params=[
        pytest.param("sensor", id="percentage"),
        pytest.param("binary_sensor", id="binary"),
    ]
)
def source_sensor(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    source_device: dr.DeviceEntry,
    note_source: str,
    request: pytest.FixtureRequest,
) -> er.RegistryEntry:
    """Register a source battery sensor and publish its initial state."""
    domain = request.param
    unit = {"sensor": PERCENTAGE, "binary_sensor": None}[domain]
    entity = entity_registry.async_get_or_create(
        domain,
        "test",
        "door-battery",
        suggested_object_id="door_battery",
        original_name="Battery",
        original_device_class=SensorDeviceClass.BATTERY,
        unit_of_measurement=unit,
        device_id={
            "device": source_device.id,
            "entity": source_device.id,
            "standalone-entity": None,
        }[note_source],
    )
    attributes = {
        EntityStateAttribute.DEVICE_CLASS: SensorDeviceClass.BATTERY,
        EntityStateAttribute.FRIENDLY_NAME: "Door battery",
        **{
            "sensor": {EntityStateAttribute.UNIT_OF_MEASUREMENT: PERCENTAGE},
            "binary_sensor": {},
        }[domain],
    }
    hass.states.async_set(
        entity.entity_id, {"sensor": "55", "binary_sensor": "off"}[domain], attributes
    )

    for object_id, device_class, unit in (
        ("a_temperature", SensorDeviceClass.TEMPERATURE, "°C"),
        ("b_battery_voltage", SensorDeviceClass.BATTERY, "V"),
    ):
        other_entity = entity_registry.async_get_or_create(
            "sensor",
            "test",
            object_id,
            suggested_object_id=object_id,
            device_id=source_device.id,
            original_device_class=device_class,
            unit_of_measurement=unit,
        )
        hass.states.async_set(
            other_entity.entity_id,
            "3",
            {
                EntityStateAttribute.DEVICE_CLASS: device_class,
                EntityStateAttribute.UNIT_OF_MEASUREMENT: unit,
            },
        )
    return entity


@pytest.fixture
def mock_subentry(
    source_device: dr.DeviceEntry,
    source_sensor: er.RegistryEntry,
    note_source: str,
) -> ConfigSubentry:
    """Create a saved note pointing to a mock device or battery entity."""
    source_data = {
        "device": {CONF_DEVICE_ID: source_device.id},
        "entity": {
            CONF_DEVICE_ID: source_device.id,
            CONF_SOURCE_ENTITY_ID: source_sensor.entity_id,
        },
        "standalone-entity": {CONF_SOURCE_ENTITY_ID: source_sensor.entity_id},
    }[note_source]
    return ConfigSubentry(
        data=MappingProxyType(
            {
                **source_data,
                CONF_BATTERY_TYPE: "AA",
                CONF_BATTERY_QUANTITY: 2,
                CONF_BATTERY_LOW_THRESHOLD: 15,
                CONF_BATTERY_INCREASE_THRESHOLD: 25,
                CONF_NOTE: "Under the cover",
                CONF_ADVANCED_SETTINGS: {},
            }
        ),
        subentry_id="battery-note-subentry",
        subentry_type=SUBENTRY_BATTERY_NOTE,
        title="Door battery note",
        unique_id="bn_door_battery",
    )


@pytest.fixture
def mock_config_entry(
    mock_config_entry: MockConfigEntry, mock_subentry: ConfigSubentry
) -> MockConfigEntry:
    """Add the saved note to the parent entry before integration setup."""
    return MockConfigEntry(
        domain=DOMAIN,
        version=mock_config_entry.version,
        title=mock_config_entry.title,
        data=mock_config_entry.data,
        options=mock_config_entry.options,
        subentries_data=[mock_subentry.as_dict()],
    )


@pytest.fixture
async def orphaned_config_entry(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    note_source: str,
    source_sensor: er.RegistryEntry,
) -> MockConfigEntry:
    """Load a saved note after its source has been removed from the registry."""
    subentry = next(iter(mock_config_entry.subentries.values()))
    remove_source, source_id = {
        "device": (
            dr.async_get(hass).async_remove_device,
            subentry.data.get(CONF_DEVICE_ID),
        ),
        "entity": (er.async_get(hass).async_remove, source_sensor.entity_id),
        "standalone-entity": (er.async_get(hass).async_remove, source_sensor.entity_id),
    }[note_source]
    remove_source(source_id)
    await hass.async_block_till_done()
    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert mock_config_entry.runtime_data.subentry_coordinators[
        subentry.subentry_id
    ].is_orphaned
    assert not er.async_entries_for_config_entry(
        er.async_get(hass), mock_config_entry.entry_id
    )
    assert (
        ir.async_get(hass).async_get_issue(
            DOMAIN, missing_device_issue_id(subentry.subentry_id)
        )
        is None
    )
    return mock_config_entry


@pytest.fixture(
    params=[
        pytest.param("async_unload", id="unload"),
        pytest.param("async_remove", id="remove"),
        pytest.param("remove_subentry", id="remove-subentry"),
        pytest.param("async_reload", id="reload"),
    ]
)
def cleanup_operation(
    hass: HomeAssistant,
    mock_subentry: ConfigSubentry,
    request: pytest.FixtureRequest,
) -> Callable[[str], Awaitable[bool]]:
    """Select a lifecycle operation that removes the current note entities."""

    async def remove_subentry(entry_id: str) -> bool:
        entry = hass.config_entries.async_get_entry(entry_id)
        assert entry is not None
        return hass.config_entries.async_remove_subentry(
            entry, mock_subentry.subentry_id
        )

    return {
        "async_unload": hass.config_entries.async_unload,
        "async_remove": hass.config_entries.async_remove,
        "remove_subentry": remove_subentry,
        "async_reload": hass.config_entries.async_reload,
    }[request.param]


@pytest.fixture
def template_config_entry(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_subentry: ConfigSubentry,
) -> MockConfigEntry:
    """Create a note with percentage and low templates sharing a source state."""
    hass.states.async_set("sensor.template_battery", "50")
    subentry = replace(
        mock_subentry,
        data=MappingProxyType(
            {
                **mock_subentry.data,
                CONF_ADVANCED_SETTINGS: {
                    CONF_BATTERY_PERCENTAGE_TEMPLATE: "{{ states('sensor.template_battery') | float(0) }}",
                    CONF_BATTERY_LOW_TEMPLATE: "{{ states('sensor.template_battery') | float(0) < 10 }}",
                },
            }
        ),
    )
    return MockConfigEntry(
        domain=DOMAIN,
        version=mock_config_entry.version,
        title=mock_config_entry.title,
        data=mock_config_entry.data,
        options=mock_config_entry.options,
        subentries_data=[subentry.as_dict()],
    )


async def test_setup_subentry(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    source_sensor: er.RegistryEntry,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test note setup creates the expected entities and attaches them to the source."""
    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    mock_subentry = next(iter(mock_config_entry.subentries.values()))
    assert (
        mock_config_entry.runtime_data.loaded_subentries == mock_config_entry.subentries
    )
    coordinator = mock_config_entry.runtime_data.subentry_coordinators[
        mock_subentry.subentry_id
    ]
    assert not coordinator.is_orphaned
    wrapped_source = {
        "sensor": coordinator.wrapped_battery,
        "binary_sensor": coordinator.wrapped_battery_low,
    }[source_sensor.domain]
    assert wrapped_source is not None
    assert wrapped_source.entity_id == source_sensor.entity_id
    assert (
        mock_config_entry.runtime_data.loaded_subentries[mock_subentry.subentry_id]
        == mock_subentry
    )

    entries = er.async_entries_for_config_entry(
        entity_registry, mock_config_entry.entry_id
    )
    assert entries
    expected_device_id = mock_subentry.data.get(CONF_DEVICE_ID)
    for entry in entries:
        assert entry.config_subentry_id == mock_subentry.subentry_id
        assert entry.device_id == expected_device_id
        assert hass.states.get(entry.entity_id) is not None

    assert {
        entry.entity_id: {
            "registry_entry": entry,
            "state": hass.states.get(entry.entity_id),
        }
        for entry in entries
    } == snapshot(exclude=props("device_id"))


@pytest.fixture
def percentage_source_units(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    source_sensor: er.RegistryEntry,
    request: pytest.FixtureRequest,
) -> None:
    """Configure registry and live units independently before loading the note."""
    registry_unit, live_unit, state_present = request.param
    entity_registry.async_update_entity(
        source_sensor.entity_id, unit_of_measurement=registry_unit
    )
    if state_present:
        hass.states.async_set(
            source_sensor.entity_id,
            "55",
            {
                EntityStateAttribute.DEVICE_CLASS: SensorDeviceClass.BATTERY,
                EntityStateAttribute.UNIT_OF_MEASUREMENT: live_unit,
            },
        )
    else:
        hass.states.async_remove(source_sensor.entity_id)


@pytest.mark.parametrize(
    "source_sensor", [pytest.param("sensor", id="percentage")], indirect=True
)
@pytest.mark.parametrize(
    ("percentage_source_units", "expected_match"),
    [
        pytest.param((None, PERCENTAGE, True), True, id="live-unit-fallback"),
        pytest.param((PERCENTAGE, None, False), True, id="registry-unit-without-state"),
        pytest.param(
            (PERCENTAGE, PERCENTAGE, True), True, id="matching-percentage-units"
        ),
        pytest.param((None, None, False), False, id="no-unit-or-state"),
        pytest.param((None, None, True), False, id="state-without-unit"),
        pytest.param((None, "V", True), False, id="live-voltage-unit"),
        pytest.param(
            ("V", PERCENTAGE, True), False, id="registry-voltage-takes-precedence"
        ),
    ],
    indirect=["percentage_source_units"],
)
@pytest.mark.usefixtures("percentage_source_units")
async def test_link_battery_percentage_units(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    source_sensor: er.RegistryEntry,
    entity_registry: er.EntityRegistry,
    expected_match: bool,
) -> None:
    """Test setup links percentage sources using registry units before live units."""
    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    mock_subentry = next(iter(mock_config_entry.subentries.values()))
    coordinator = mock_config_entry.runtime_data.subentry_coordinators[
        mock_subentry.subentry_id
    ]
    assert not coordinator.is_orphaned
    assert (
        coordinator.wrapped_battery
        == {
            True: entity_registry.async_get(source_sensor.entity_id),
            False: None,
        }[expected_match]
    )
    battery_plus_id = entity_registry.async_get_entity_id(
        "sensor", DOMAIN, f"{mock_subentry.unique_id}_battery_plus"
    )
    assert (battery_plus_id is not None) is expected_match


@pytest.mark.parametrize("source_sensor", ["sensor"], indirect=True)
async def test_previous_percentage_source(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_subentry: ConfigSubentry,
    entity_registry: er.EntityRegistry,
    source_sensor: er.RegistryEntry,
) -> None:
    """Reuse the existing Battery+ link while a sleeping sensor has no unit."""
    entry = mock_config_entry
    await setup_integration(hass, entry)
    plus_id = entity_registry.async_get_entity_id(
        "sensor", DOMAIN, f"{mock_subentry.unique_id}_battery_plus"
    )
    low_id = entity_registry.async_get_entity_id(
        "binary_sensor", DOMAIN, f"{mock_subentry.unique_id}_battery_low"
    )
    assert plus_id is not None
    assert low_id is not None
    source_id = source_sensor.entity_id
    entity_registry.async_update_entity(source_id, unit_of_measurement=None)
    hass.states.async_set(source_id, STATE_UNAVAILABLE)
    await hass.async_block_till_done()
    assert await hass.config_entries.async_reload(entry.entry_id)

    coordinator = entry.runtime_data.subentry_coordinators[mock_subentry.subentry_id]
    assert coordinator.wrapped_battery == entity_registry.async_get(source_id)
    assert hass.states.get(plus_id).state == STATE_UNAVAILABLE
    assert hass.states.get(low_id).state == STATE_UNAVAILABLE

    hass.states.async_set(
        source_id, "3.1", {EntityStateAttribute.UNIT_OF_MEASUREMENT: "V"}
    )
    await hass.async_block_till_done()
    assert hass.states.get(plus_id).state == STATE_UNAVAILABLE
    assert hass.states.get(low_id).state == STATE_UNAVAILABLE
    assert coordinator.current_battery_level is None

    hass.states.async_set(
        source_id, "5", {EntityStateAttribute.UNIT_OF_MEASUREMENT: PERCENTAGE}
    )
    await hass.async_block_till_done()
    assert hass.states.get(plus_id).state == "5.0"
    assert hass.states.get(low_id).state == "on"
    assert (
        entry.runtime_data.subentry_coordinators[mock_subentry.subentry_id]
        is coordinator
    )


@pytest.mark.parametrize("source_sensor", ["sensor"], indirect=True)
@pytest.mark.parametrize(
    ("changes", "live_unit"),
    [
        pytest.param({"unit_of_measurement": "V"}, PERCENTAGE, id="registry-volts"),
        pytest.param({}, "V", id="live-volts"),
        pytest.param(
            {"disabled_by": er.RegistryEntryDisabler.USER}, None, id="disabled"
        ),
        pytest.param(
            {"original_device_class": SensorDeviceClass.VOLTAGE}, None, id="wrong-class"
        ),
    ],
)
async def test_reject_incompatible_previous_source(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    source_sensor: er.RegistryEntry,
    changes: dict[str, Any],
    live_unit: str | None,
) -> None:
    """A saved link cannot override disabled sources or incompatible metadata."""
    await setup_integration(hass, mock_config_entry)
    er.async_get(hass).async_update_entity(
        source_sensor.entity_id, **{"unit_of_measurement": None, **changes}
    )
    hass.states.async_set(
        source_sensor.entity_id,
        "3.1",
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: live_unit},
    )
    await hass.async_block_till_done()
    assert await hass.config_entries.async_reload(mock_config_entry.entry_id)

    coordinator = next(
        iter(mock_config_entry.runtime_data.subentry_coordinators.values())
    )
    assert coordinator.wrapped_battery is None
    assert not coordinator.is_orphaned


@pytest.mark.parametrize("source_sensor", ["sensor"], indirect=True)
@pytest.mark.parametrize(
    "percentage_source_units", [(None, None, False)], indirect=True
)
@pytest.mark.parametrize(
    "units",
    [
        pytest.param((None, PERCENTAGE), id="live"),
        pytest.param((PERCENTAGE, None), id="registry"),
    ],
)
@pytest.mark.usefixtures("percentage_source_units")
async def test_percentage_unit_arrives_after_setup(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    source_sensor: er.RegistryEntry,
    freezer: FrozenDateTimeFactory,
    units: tuple[str | None, str | None],
) -> None:
    """Create both wrappers when an unconfirmed battery first reports its unit."""
    registry_unit, live_unit = units
    entity_registry = er.async_get(hass)
    entry = mock_config_entry
    mock_subentry = next(iter(entry.subentries.values()))
    await setup_integration(hass, entry)
    coordinator = entry.runtime_data.subentry_coordinators[mock_subentry.subentry_id]
    assert not coordinator.is_orphaned
    assert coordinator.wrapped_battery is None
    source_id = source_sensor.entity_id
    with patch.object(
        hass.config_entries, "async_reload", wraps=hass.config_entries.async_reload
    ) as reload_entry:
        hass.states.async_set(source_id, "5")
        freezer.tick(timedelta(minutes=5))
        async_fire_time_changed(hass, dt_util.utcnow())
        await hass.async_block_till_done(wait_background_tasks=True)
        reload_entry.assert_not_awaited()
        assert (
            ir.async_get(hass).async_get_issue(
                DOMAIN, missing_device_issue_id(mock_subentry.subentry_id)
            )
            is None
        )

        hass.states.async_set(
            source_id, "5", {EntityStateAttribute.UNIT_OF_MEASUREMENT: live_unit}
        )
        await hass.async_block_till_done()
        entity_registry.async_update_entity(
            source_id, unit_of_measurement=registry_unit
        )
        await hass.async_block_till_done()
        freezer.tick(timedelta(seconds=2))
        async_fire_time_changed(hass, dt_util.utcnow())
        await hass.async_block_till_done(wait_background_tasks=True)
        reload_entry.assert_awaited_once_with(entry.entry_id)

    plus_id = entity_registry.async_get_entity_id(
        "sensor", DOMAIN, f"{mock_subentry.unique_id}_battery_plus"
    )
    low_id = entity_registry.async_get_entity_id(
        "binary_sensor", DOMAIN, f"{mock_subentry.unique_id}_battery_low"
    )
    assert plus_id is not None
    assert low_id is not None
    assert hass.states.get(plus_id).state == "5.0"
    assert hass.states.get(low_id).state == "on"


@pytest.mark.parametrize("note_source", ["device"])
@pytest.mark.parametrize("source_sensor", ["sensor"], indirect=True)
@pytest.mark.parametrize(
    "percentage_source_units", [(None, None, False)], indirect=True
)
@pytest.mark.usefixtures("percentage_source_units")
async def test_pending_unit_listener_cleanup(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    source_sensor: er.RegistryEntry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Unloading cancels a pending reload and removes other source listeners."""
    device_id = source_sensor.device_id
    second = entity_registry.async_get_or_create(
        "sensor",
        "test",
        "second",
        device_id=device_id,
        original_device_class=SensorDeviceClass.BATTERY,
    )
    await setup_integration(hass, mock_config_entry)
    with patch.object(hass.config_entries, "async_reload") as reload_entry:
        entity_registry.async_update_entity(
            second.entity_id, unit_of_measurement=PERCENTAGE
        )
        await hass.async_block_till_done()
        assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
        hass.states.async_set(
            source_sensor.entity_id,
            "5",
            {EntityStateAttribute.UNIT_OF_MEASUREMENT: PERCENTAGE},
        )
        await hass.async_block_till_done()
        freezer.tick(timedelta(seconds=2))
        async_fire_time_changed(hass, dt_util.utcnow())
        await hass.async_block_till_done(wait_background_tasks=True)
        reload_entry.assert_not_awaited()


@pytest.mark.parametrize("note_source", ["device"])
@pytest.mark.parametrize("source_sensor", ["sensor"], indirect=True)
@pytest.mark.parametrize(
    "percentage_source_units", [(None, None, False)], indirect=True
)
@pytest.mark.usefixtures("percentage_source_units")
async def test_sleeping_devices_wake_together(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    source_sensor: er.RegistryEntry,
    source_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Follow a pending device sensor rename and batch both recoveries into one reload."""
    registry = er.async_get(hass)
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=source_config_entry.entry_id,
        identifiers={("test", "second-device")},
    )
    second = registry.async_get_or_create(
        "sensor",
        "test",
        "second",
        device_id=device.id,
        original_device_class=SensorDeviceClass.BATTERY,
    )
    first_note = next(iter(mock_config_entry.subentries.values()))
    second_note = replace(
        first_note,
        unique_id="bn_second",
        subentry_id="second-note",
        data=MappingProxyType({**first_note.data, CONF_DEVICE_ID: device.id}),
    )
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=mock_config_entry.version,
        options=mock_config_entry.options,
        subentries_data=[first_note.as_dict(), second_note.as_dict()],
    )
    await setup_integration(hass, entry)
    renamed = registry.async_update_entity(
        source_sensor.entity_id, new_entity_id="sensor.renamed_battery"
    )
    await hass.async_block_till_done()
    with patch.object(
        hass.config_entries, "async_reload", wraps=hass.config_entries.async_reload
    ) as reload_entry:
        for source in (renamed, second):
            hass.states.async_set(
                source.entity_id,
                "45",
                {EntityStateAttribute.UNIT_OF_MEASUREMENT: PERCENTAGE},
            )
            await hass.async_block_till_done()
        freezer.tick(timedelta(seconds=2))
        async_fire_time_changed(hass, dt_util.utcnow())
        await hass.async_block_till_done(wait_background_tasks=True)
        reload_entry.assert_awaited_once_with(entry.entry_id)
    coordinators = entry.runtime_data.subentry_coordinators
    assert (
        coordinators[first_note.subentry_id].wrapped_battery.entity_id
        == renamed.entity_id
    )
    assert (
        coordinators[second_note.subentry_id].wrapped_battery.entity_id
        == second.entity_id
    )


async def test_subentry_follows_source(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_subentry: ConfigSubentry,
    source_sensor: er.RegistryEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test loaded notes respond to real source battery state changes."""
    await setup_integration(hass, mock_config_entry)
    assert mock_config_entry.state is ConfigEntryState.LOADED

    source_state = hass.states.get(source_sensor.entity_id)
    assert source_state is not None
    hass.states.async_set(
        source_sensor.entity_id,
        {"sensor": "5", "binary_sensor": "on"}[source_sensor.domain],
        source_state.attributes,
    )
    await hass.async_block_till_done()

    suffix = {"sensor": "_battery_plus", "binary_sensor": "_battery_low"}[
        source_sensor.domain
    ]
    target_entity_id = entity_registry.async_get_entity_id(
        source_sensor.domain, DOMAIN, f"{mock_subentry.unique_id}{suffix}"
    )
    assert target_entity_id is not None
    state = hass.states.get(target_entity_id)
    assert state is not None
    assert state.state == {"sensor": "5.0", "binary_sensor": "on"}[source_sensor.domain]

    low_entity_id = entity_registry.async_get_entity_id(
        "binary_sensor", DOMAIN, f"{mock_subentry.unique_id}_battery_low"
    )
    assert low_entity_id is not None
    low_state = hass.states.get(low_entity_id)
    assert low_state is not None
    assert low_state.state == "on"


async def test_setup_clears_missing_device_issue_when_source_is_present(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_subentry: ConfigSubentry,
) -> None:
    """Test setup clears a missing-source issue left by an earlier run."""
    issue_id = missing_device_issue_id(mock_subentry.subentry_id)
    ir.async_create_issue(
        hass,
        DOMAIN,
        issue_id,
        data={
            "entry_id": mock_config_entry.entry_id,
            "subentry_id": mock_subentry.subentry_id,
            "device_id": mock_subentry.data.get(CONF_DEVICE_ID),
            "source_entity_id": mock_subentry.data.get(CONF_SOURCE_ENTITY_ID),
        },
        is_fixable=True,
        severity=ir.IssueSeverity.WARNING,
        translation_key="missing_device",
        translation_placeholders={"name": mock_subentry.title},
    )
    issue_registry = ir.async_get(hass)
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is not None

    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert mock_subentry.subentry_id in mock_config_entry.subentries
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None


async def test_link_retry_restores_source(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    note_source: str,
    source_sensor: er.RegistryEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a source available at the retry causes a reload and creates entities."""
    entry = mock_config_entry
    subentry = next(iter(entry.subentries.values()))
    source_registry = {
        "device": dr.async_get(hass),
        "entity": er.async_get(hass),
        "standalone-entity": er.async_get(hass),
    }[note_source]
    with patch.object(source_registry, "async_get", return_value=None):
        await setup_integration(hass, entry)

    coordinator = entry.runtime_data.subentry_coordinators[subentry.subentry_id]
    assert coordinator.is_orphaned
    assert not er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
    issue_id = missing_device_issue_id(subentry.subentry_id)
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is None

    with patch.object(
        hass.config_entries, "async_reload", wraps=hass.config_entries.async_reload
    ) as reload_entry:
        freezer.tick(timedelta(seconds=119))
        async_fire_time_changed(hass, dt_util.utcnow())
        await hass.async_block_till_done(wait_background_tasks=True)

        reload_entry.assert_not_awaited()
        assert coordinator.is_orphaned
        assert not er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
        assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is None

        freezer.tick(timedelta(seconds=1))
        async_fire_time_changed(hass, dt_util.utcnow())
        await hass.async_block_till_done(wait_background_tasks=True)

        reload_entry.assert_awaited_once_with(entry.entry_id)
        assert not coordinator.is_orphaned
        assert entry.state is ConfigEntryState.LOADED
        restored_coordinator = entry.runtime_data.subentry_coordinators[
            subentry.subentry_id
        ]
        assert restored_coordinator is not coordinator
        assert not restored_coordinator.is_orphaned
        wrapped_source = {
            "sensor": restored_coordinator.wrapped_battery,
            "binary_sensor": restored_coordinator.wrapped_battery_low,
        }[source_sensor.domain]
        assert wrapped_source is not None
        assert wrapped_source.entity_id == source_sensor.entity_id
        entities = er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
        assert entities
        assert all(
            entity.config_subentry_id == subentry.subentry_id for entity in entities
        )
        suffix = {"sensor": "_battery_plus", "binary_sensor": "_battery_low"}[
            source_sensor.domain
        ]
        entity_id = er.async_get(hass).async_get_entity_id(
            source_sensor.domain, DOMAIN, f"{subentry.unique_id}{suffix}"
        )
        assert entity_id is not None
        state = hass.states.get(entity_id)
        assert state is not None
        assert (
            state.state
            == {"sensor": "55.0", "binary_sensor": "off"}[source_sensor.domain]
        )
        assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is None

        freezer.tick(timedelta(minutes=2))
        async_fire_time_changed(hass, dt_util.utcnow())
        await hass.async_block_till_done(wait_background_tasks=True)
        reload_entry.assert_awaited_once_with(entry.entry_id)


async def test_link_retry_source_still_missing(
    hass: HomeAssistant,
    orphaned_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a source missing after two minutes creates one repair without reloading."""
    entry = orphaned_config_entry
    subentry = next(iter(entry.subentries.values()))
    coordinator = entry.runtime_data.subentry_coordinators[subentry.subentry_id]
    issue_id = missing_device_issue_id(subentry.subentry_id)
    with (
        patch.object(hass.config_entries, "async_reload") as reload_entry,
        patch(
            "custom_components.battery_notes.coordinator.ir.async_create_issue",
            wraps=ir.async_create_issue,
        ) as create_issue,
    ):
        freezer.tick(timedelta(seconds=119))
        async_fire_time_changed(hass, dt_util.utcnow())
        await hass.async_block_till_done(wait_background_tasks=True)
        create_issue.assert_not_called()
        reload_entry.assert_not_awaited()

        freezer.tick(timedelta(seconds=1))
        async_fire_time_changed(hass, dt_util.utcnow())
        await hass.async_block_till_done(wait_background_tasks=True)

        issue = ir.async_get(hass).async_get_issue(DOMAIN, issue_id)
        assert issue is not None
        assert issue.config_entry_id == entry.entry_id
        assert issue.config_subentry_id == subentry.subentry_id
        assert issue.is_fixable
        assert issue.severity is ir.IssueSeverity.WARNING
        assert issue.translation_key == "missing_device"
        assert issue.translation_placeholders == {"name": subentry.title}
        assert issue.data == {
            "entry_id": entry.entry_id,
            "subentry_id": subentry.subentry_id,
            "device_id": coordinator.device_id,
            "source_entity_id": coordinator.source_entity_id,
        }
        assert coordinator.is_orphaned
        assert not er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
        create_issue.assert_called_once()
        reload_entry.assert_not_awaited()

        freezer.tick(timedelta(minutes=2))
        async_fire_time_changed(hass, dt_util.utcnow())
        await hass.async_block_till_done(wait_background_tasks=True)
        create_issue.assert_called_once()
        reload_entry.assert_not_awaited()


@pytest.mark.parametrize("note_source", ["device"])
async def test_refresh_note_issues(
    hass: HomeAssistant,
    orphaned_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Keep ignored issues during retry and remove stale issues on refresh."""
    entry = orphaned_config_entry
    issue_id = missing_device_issue_id(next(iter(entry.subentries)))
    stale_issue_id = composite_device_issue_id("removed-subentry")
    freezer.tick(timedelta(minutes=2))
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()

    registry = ir.async_get(hass)
    ir.async_ignore_issue(hass, DOMAIN, issue_id, ignore=True)
    ignored_issue = registry.async_get_issue(DOMAIN, issue_id)
    assert ignored_issue is not None
    ir.async_create_issue(
        hass,
        DOMAIN,
        stale_issue_id,
        config_entry_id=entry.entry_id,
        is_fixable=True,
        severity=ir.IssueSeverity.WARNING,
        translation_key="composite_device_id",
    )

    assert await hass.config_entries.async_reload(entry.entry_id)
    assert registry.async_get_issue(DOMAIN, stale_issue_id) is None
    assert registry.async_get_issue(DOMAIN, issue_id) == ignored_issue

    freezer.tick(timedelta(minutes=2))
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()
    assert registry.async_get_issue(DOMAIN, issue_id) == ignored_issue

    await hass.config_entries.async_remove(entry.entry_id)
    assert registry.async_get_issue(DOMAIN, issue_id) is None


@pytest.mark.parametrize("note_source", ["device"])
async def test_remove_note_clears_repair_issues(
    hass: HomeAssistant,
    orphaned_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test Core removes the linked issue and the integration clears a legacy issue."""
    entry = orphaned_config_entry
    subentry_id = next(iter(entry.subentries))
    issue_id = missing_device_issue_id(subentry_id)
    legacy_issue_id = composite_device_issue_id(subentry_id)
    freezer.tick(timedelta(minutes=2))
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()

    registry = ir.async_get(hass)
    assert registry.async_get_issue(DOMAIN, issue_id) is not None
    ir.async_create_issue(
        hass,
        DOMAIN,
        legacy_issue_id,
        is_fixable=True,
        severity=ir.IssueSeverity.WARNING,
        translation_key="composite_device_id",
    )

    assert hass.config_entries.async_remove_subentry(entry, subentry_id)
    assert registry.async_get_issue(DOMAIN, issue_id) is None
    await hass.async_block_till_done()
    assert registry.async_get_issue(DOMAIN, legacy_issue_id) is None


@pytest.mark.parametrize("note_source", ["device"])
async def test_pending_link_retry_after_subentry_removal(
    hass: HomeAssistant, orphaned_config_entry: MockConfigEntry
) -> None:
    """Test a queued retry cannot raise an issue for a removed note."""
    entry = orphaned_config_entry
    subentry_id = next(iter(entry.subentries))
    with patch(
        "custom_components.battery_notes.coordinator.async_call_later",
        return_value=Mock(),
    ) as schedule_retry:
        assert await hass.config_entries.async_reload(entry.entry_id)

    schedule_retry.assert_called_once()
    retry = schedule_retry.call_args.args[2]
    assert hass.config_entries.async_remove_subentry(entry, subentry_id)
    retry(dt_util.utcnow())
    await hass.async_block_till_done()

    assert (
        ir.async_get(hass).async_get_issue(DOMAIN, missing_device_issue_id(subentry_id))
        is None
    )


async def test_orphaned_note_configuration(
    orphaned_config_entry: MockConfigEntry,
) -> None:
    """Test an orphaned note still exposes its configuration."""
    entry = orphaned_config_entry
    subentry = next(iter(entry.subentries.values()))
    coordinator = entry.runtime_data.subentry_coordinators[subentry.subentry_id]

    assert coordinator.device_name == "Door battery note"
    assert coordinator.battery_type_and_quantity == "2× AA"
    assert coordinator.battery_note == "Under the cover"
    assert coordinator.battery_low_threshold == 15
    assert coordinator.battery_increased_threshold == 25
    assert coordinator.battery_low_template is None
    assert coordinator.battery_low is False


@pytest.mark.parametrize(
    "operation",
    [
        pytest.param("async_unload", id="unload"),
        pytest.param("async_remove", id="remove"),
    ],
)
async def test_link_retry_cancelled_on_unload(
    hass: HomeAssistant,
    orphaned_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    operation: str,
) -> None:
    """Test unloading or removing the entry cancels the pending source retry."""
    entry = orphaned_config_entry
    subentry = next(iter(entry.subentries.values()))
    assert await getattr(hass.config_entries, operation)(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.NOT_LOADED

    with (
        patch.object(hass.config_entries, "async_reload") as reload_entry,
        patch(
            "custom_components.battery_notes.coordinator.ir.async_create_issue",
            wraps=ir.async_create_issue,
        ) as create_issue,
    ):
        freezer.tick(timedelta(minutes=2))
        async_fire_time_changed(hass, dt_util.utcnow())
        await hass.async_block_till_done(wait_background_tasks=True)

    reload_entry.assert_not_awaited()
    create_issue.assert_not_called()
    assert (
        ir.async_get(hass).async_get_issue(
            DOMAIN, missing_device_issue_id(subentry.subentry_id)
        )
        is None
    )


@pytest.mark.parametrize("note_source", ["device"])
async def test_wrapped_source_listeners_after_repeated_renames(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    source_sensor: er.RegistryEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Track repeated source renames after renaming the Battery Notes entity."""
    await setup_integration(hass, mock_config_entry)
    subentry = next(iter(mock_config_entry.subentries.values()))
    coordinator = mock_config_entry.runtime_data.subentry_coordinators[
        subentry.subentry_id
    ]
    domain = source_sensor.domain
    suffix, updates = {
        "sensor": ("battery_plus", (("20", "20.0"), ("5", "5.0"))),
        "binary_sensor": ("battery_low", (("on", "on"), ("off", "off"))),
    }[domain]
    entity_id = entity_registry.async_get_entity_id(
        domain, DOMAIN, f"{subentry.unique_id}_{suffix}"
    )
    assert entity_id is not None
    platform = next(
        item for item in async_get_platforms(hass, DOMAIN) if entity_id in item.entities
    )
    on_remove = Mock()
    platform.entities[entity_id].async_on_remove(on_remove)

    renamed_id = f"{domain}.renamed_note"
    entity_registry.async_update_entity(entity_id, new_entity_id=renamed_id)

    source_id = source_sensor.entity_id
    source_state = hass.states.get(source_id)
    assert source_state is not None
    for count, (value, expected) in enumerate(updates, 1):
        new_source_id = f"{domain}.renamed_source_{count}"
        entity_registry.async_update_entity(source_id, new_entity_id=new_source_id)
        hass.states.async_set(new_source_id, value, source_state.attributes)
        await hass.async_block_till_done()
        assert hass.states.get(renamed_id).state == expected
        assert (
            entity_registry.async_get(renamed_id).options[DOMAIN]["entity_id"]
            == new_source_id
        )

        with patch.object(
            coordinator,
            "async_request_refresh",
            wraps=coordinator.async_request_refresh,
        ) as refresh:
            hass.states.async_set(source_id, value, source_state.attributes)
            await hass.async_block_till_done()
            refresh.assert_not_awaited()
        source_id = new_source_id

    on_remove.assert_not_called()
    assert hass.states.get(entity_id) is None
    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    on_remove.assert_called_once()
    with patch.object(coordinator, "async_request_refresh") as refresh:
        hass.states.async_set(source_id, updates[0][0], source_state.attributes)
        await hass.async_block_till_done()
        refresh.assert_not_awaited()


async def test_source_listeners_removed(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    source_sensor: er.RegistryEntry,
    cleanup_operation: Callable[[str], Awaitable[bool]],
) -> None:
    """Test removed entities stop handling source changes, reports, and renames."""
    await setup_integration(hass, mock_config_entry)
    subentry = next(iter(mock_config_entry.subentries.values()))
    coordinator = mock_config_entry.runtime_data.subentry_coordinators[
        subentry.subentry_id
    ]
    wrapped_source = {
        "sensor": coordinator.wrapped_battery,
        "binary_sensor": coordinator.wrapped_battery_low,
    }[source_sensor.domain]
    with patch.object(
        coordinator, "async_request_refresh", wraps=coordinator.async_request_refresh
    ) as refresh:
        assert await cleanup_operation(mock_config_entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

        state = hass.states.get(source_sensor.entity_id)
        assert state is not None
        value = {"sensor": "5", "binary_sensor": "on"}[source_sensor.domain]
        hass.states.async_set(source_sensor.entity_id, value, state.attributes)
        await hass.async_block_till_done(wait_background_tasks=True)
        hass.states.async_set(source_sensor.entity_id, value, state.attributes)
        await hass.async_block_till_done(wait_background_tasks=True)
        er.async_get(hass).async_update_entity(
            source_sensor.entity_id,
            new_entity_id=f"{source_sensor.domain}.renamed_battery",
        )
        await hass.async_block_till_done(wait_background_tasks=True)

    refresh.assert_not_awaited()
    assert {
        "sensor": coordinator.wrapped_battery,
        "binary_sensor": coordinator.wrapped_battery_low,
    }[source_sensor.domain] is wrapped_source


async def test_template_listeners_removed(
    hass: HomeAssistant,
    template_config_entry: MockConfigEntry,
    cleanup_operation: Callable[[str], Awaitable[bool]],
) -> None:
    """Test removed template entities stop updating their previous coordinator."""
    await setup_integration(hass, template_config_entry)
    subentry = next(iter(template_config_entry.subentries.values()))
    coordinator = template_config_entry.runtime_data.subentry_coordinators[
        subentry.subentry_id
    ]
    assert float(coordinator.current_battery_level) == 50
    assert coordinator.battery_low_template_state is False

    assert await cleanup_operation(template_config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    hass.states.async_set("sensor.template_battery", "5")
    await hass.async_block_till_done(wait_background_tasks=True)

    assert float(coordinator.current_battery_level) == 50
    assert coordinator.battery_low_template_state is False


@pytest.mark.parametrize(
    ("cleanup_operation", "expected_startups"),
    [
        pytest.param("async_unload", 0, id="unload"),
        pytest.param("async_remove", 0, id="remove"),
        pytest.param("remove_subentry", 0, id="remove-subentry"),
        pytest.param("async_reload", 1, id="reload"),
    ],
    indirect=["cleanup_operation"],
)
async def test_template_startup_cancelled_on_removal(
    hass: HomeAssistant,
    template_config_entry: MockConfigEntry,
    cleanup_operation: Callable[[str], Awaitable[bool]],
    expected_startups: int,
) -> None:
    """Test removed template entities cannot start tracking when HA starts."""
    with (
        patch.object(hass, "state", CoreState.not_running),
        patch(
            "custom_components.battery_notes.template_helpers.async_track_template_result",
            wraps=async_track_template_result,
        ) as template_tracker,
    ):
        await setup_integration(hass, template_config_entry)
        template_tracker.assert_not_called()

        assert await cleanup_operation(template_config_entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
        template_tracker.assert_not_called()

        hass.bus.async_fire(EVENT_HOMEASSISTANT_START)
        await hass.async_block_till_done(wait_background_tasks=True)

        # The percentage and low template entities each track their template
        assert template_tracker.call_count == 2 * expected_startups


@pytest.mark.parametrize(
    "cleanup_operation",
    [
        pytest.param("async_remove", id="integration"),
        pytest.param("remove_subentry", id="note"),
    ],
    indirect=True,
)
@pytest.mark.parametrize(
    "visibility",
    [
        pytest.param((None, er.RegistryEntryHider.INTEGRATION), id="visible"),
        pytest.param(
            (er.RegistryEntryHider.INTEGRATION, er.RegistryEntryHider.INTEGRATION),
            id="integration-hidden",
        ),
        pytest.param(
            (er.RegistryEntryHider.USER, er.RegistryEntryHider.USER), id="user-hidden"
        ),
    ],
)
async def test_remove_subentry_unhides_source(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    source_sensor: er.RegistryEntry,
    cleanup_operation: Callable[[str], Awaitable[bool]],
    visibility: tuple[er.RegistryEntryHider | None, er.RegistryEntryHider],
) -> None:
    """Test removal restores only a source that this note hid."""
    initial_hider, expected_hider = visibility
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=mock_config_entry.version,
        title=mock_config_entry.title,
        data=mock_config_entry.data,
        options={**mock_config_entry.options, CONF_HIDE_BATTERY: True},
        subentries_data=[
            subentry.as_dict() for subentry in mock_config_entry.subentries.values()
        ],
    )
    entity_registry = er.async_get(hass)
    entity_registry.async_update_entity(
        source_sensor.entity_id, hidden_by=initial_hider
    )
    await setup_integration(hass, entry)
    source = entity_registry.async_get(source_sensor.entity_id)
    assert source is not None
    assert source.hidden_by is expected_hider

    assert await cleanup_operation(entry.entry_id)
    await hass.async_block_till_done()

    source = entity_registry.async_get(source_sensor.entity_id)
    assert source is not None
    assert source.hidden_by is initial_hider


@pytest.mark.parametrize(
    "initial_hider",
    [None, er.RegistryEntryHider.INTEGRATION, er.RegistryEntryHider.USER],
)
async def test_source_hiding_disabled_preserves_visibility(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    source_sensor: er.RegistryEntry,
    entity_registry: er.EntityRegistry,
    initial_hider: er.RegistryEntryHider | None,
) -> None:
    """Test setup with hiding disabled never claims another integration's hiding."""
    entity_registry.async_update_entity(
        source_sensor.entity_id, hidden_by=initial_hider
    )
    await setup_integration(hass, mock_config_entry)
    assert entity_registry.async_get(source_sensor.entity_id).hidden_by is initial_hider


@pytest.mark.parametrize(
    ("current_hider", "expected_hider"),
    [
        pytest.param(er.RegistryEntryHider.INTEGRATION, None, id="restore-visible"),
        pytest.param(
            er.RegistryEntryHider.USER,
            er.RegistryEntryHider.USER,
            id="preserve-user-hidden",
        ),
    ],
)
async def test_disable_source_hiding(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    source_sensor: er.RegistryEntry,
    current_hider: er.RegistryEntryHider,
    expected_hider: er.RegistryEntryHider | None,
) -> None:
    """Test saved ownership survives reload and clears when hiding is disabled."""
    entity_registry = er.async_get(hass)
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry,
        options={**mock_config_entry.options, CONF_HIDE_BATTERY: True},
    )
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    store = mock_config_entry.runtime_data.store
    await store.async_save()
    await store.async_load()
    assert await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert (
        entity_registry.async_get(source_sensor.entity_id).hidden_by
        is er.RegistryEntryHider.INTEGRATION
    )
    assert store.hidden_entities == {
        next(iter(mock_config_entry.subentries)): {source_sensor.id}
    }

    entity_registry.async_update_entity(
        source_sensor.entity_id, hidden_by=current_hider
    )
    hass.config_entries.async_update_entry(
        mock_config_entry,
        options={**mock_config_entry.options, CONF_HIDE_BATTERY: False},
    )
    assert await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert (
        entity_registry.async_get(source_sensor.entity_id).hidden_by is expected_hider
    )
    assert store.hidden_entities == {}

    entity_registry.async_update_entity(
        source_sensor.entity_id, hidden_by=current_hider
    )
    assert await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert entity_registry.async_get(source_sensor.entity_id).hidden_by is current_hider


async def test_remove_unloaded_entry_restores_renamed_source(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    source_sensor: er.RegistryEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test removal uses saved registry IDs without loaded coordinators."""
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry,
        options={**mock_config_entry.options, CONF_HIDE_BATTERY: True},
    )
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    await mock_config_entry.runtime_data.store.async_save()
    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    hass.data.pop(DATA_REGISTRY)
    renamed = f"{source_sensor.domain}.renamed_battery"
    entity_registry.async_update_entity(source_sensor.entity_id, new_entity_id=renamed)

    assert await hass.config_entries.async_remove(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert entity_registry.async_get(renamed).hidden_by is None


@pytest.fixture
def legacy_visibility_entry(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    source_sensor: er.RegistryEntry,
) -> None:
    """Provide a v4 entry with the source link saved by its wrapper entity."""
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(mock_config_entry, version=4)
    registry = er.async_get(hass)
    wrapper = registry.async_get_or_create(
        source_sensor.domain,
        DOMAIN,
        "legacy-wrapper",
        config_entry=mock_config_entry,
        config_subentry_id=next(iter(mock_config_entry.subentries)),
    )
    registry.async_update_entity_options(
        wrapper.entity_id, DOMAIN, {"entity_id": source_sensor.entity_id}
    )


@pytest.mark.usefixtures("legacy_visibility_entry")
async def test_migrate_hidden_source_once(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    source_sensor: er.RegistryEntry,
    hass_storage: dict[str, Any],
) -> None:
    """Test upgrade adopts a hidden source once and persists that decision."""
    registry = er.async_get(hass)
    registry.async_update_entity(
        source_sensor.entity_id, hidden_by=er.RegistryEntryHider.INTEGRATION
    )
    hass.config_entries.async_update_entry(
        mock_config_entry,
        options={**mock_config_entry.options, CONF_HIDE_BATTERY: True},
    )
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    store = mock_config_entry.runtime_data.store
    assert store.hidden_entities == {
        next(iter(mock_config_entry.subentries)): {source_sensor.id}
    }
    assert mock_config_entry.version == 5
    assert hass_storage[STORAGE_KEY]["data"]["hidden_entities"] == {
        next(iter(mock_config_entry.subentries)): [source_sensor.id]
    }
    await store.async_load()
    assert mock_config_entry.version == 5

    hass.config_entries.async_update_entry(
        mock_config_entry,
        options={**mock_config_entry.options, CONF_HIDE_BATTERY: False},
    )
    assert await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert registry.async_get(source_sensor.entity_id).hidden_by is None
    assert store.hidden_entities == {}
    await store.async_save()
    await store.async_load()

    # Later integration hiding must not be adopted by another setup.
    registry.async_update_entity(
        source_sensor.entity_id, hidden_by=er.RegistryEntryHider.INTEGRATION
    )
    hass.config_entries.async_update_entry(
        mock_config_entry,
        options={**mock_config_entry.options, CONF_HIDE_BATTERY: True},
    )
    assert await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert store.hidden_entities == {}
    assert await hass.config_entries.async_remove(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert (
        registry.async_get(source_sensor.entity_id).hidden_by
        is er.RegistryEntryHider.INTEGRATION
    )


@pytest.mark.usefixtures("legacy_visibility_entry")
@pytest.mark.parametrize(
    "visibility",
    [
        pytest.param((er.RegistryEntryHider.USER, True), id="user-hidden"),
        pytest.param((er.RegistryEntryHider.INTEGRATION, False), id="hiding-off"),
    ],
)
async def test_migrate_hidden_source_preserves_visibility(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    source_sensor: er.RegistryEntry,
    visibility: tuple[er.RegistryEntryHider, bool],
) -> None:
    """Test migration skips user hiding and sources with hiding disabled."""
    initial_hider, hide_battery = visibility
    registry = er.async_get(hass)
    registry.async_update_entity(source_sensor.entity_id, hidden_by=initial_hider)
    hass.config_entries.async_update_entry(
        mock_config_entry,
        options={**mock_config_entry.options, CONF_HIDE_BATTERY: hide_battery},
    )
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    store = mock_config_entry.runtime_data.store
    assert store.hidden_entities == {}
    assert mock_config_entry.version == 5
    assert await hass.config_entries.async_remove(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert registry.async_get(source_sensor.entity_id).hidden_by is initial_hider
