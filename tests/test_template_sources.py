"""Test source calls through real Battery Notes template entities."""

from datetime import timedelta
from logging import ERROR
from unittest.mock import Mock

import pytest
from custom_components.battery_notes.const import (
    CONF_ADVANCED_SETTINGS,
    CONF_BATTERY_LOW_TEMPLATE,
    CONF_BATTERY_PERCENTAGE_TEMPLATE,
    CONF_RETAIN_STATE,
    DOMAIN,
    EVENT_BATTERY_INCREASED,
    EVENT_BATTERY_THRESHOLD,
)
from freezegun.api import FrozenDateTimeFactory
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_capture_events,
    async_fire_time_changed,
)

from homeassistant.components.binary_sensor import BinarySensorDeviceClass
from homeassistant.components.sensor import SensorDeviceClass
from homeassistant.const import (
    PERCENTAGE,
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    EntityStateAttribute,
    Platform,
    UnitOfSpeed,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.entity_platform import async_get_platforms
from homeassistant.helpers.selector import TemplateSelector
from homeassistant.util import dt as dt_util

from . import setup_integration

pytestmark = pytest.mark.usefixtures("mock_library_updater", "_mock_library_file")

PERCENTAGE_TEMPLATE = (
    '{{ states(battery_notes_source_entity("sensor", "battery", "%")) }}'
)
VOLTAGE_TEMPLATE = '{{ states(battery_notes_source_entity("sensor", "voltage", "V")) | float / 3 * 100 }}'


def _template_entity_id(
    entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    domain: Platform = Platform.SENSOR,
    suffix: str = "battery_plus",
) -> str:
    """Find the generated entity by its stable unique ID."""
    subentry = next(iter(entry.subentries.values()))
    entity_id = entity_registry.async_get_entity_id(
        domain, DOMAIN, f"{subentry.unique_id}_{suffix}"
    )
    assert entity_id is not None
    return entity_id


@pytest.fixture
def battery_note_source() -> str:
    """Use a device unless a test explicitly varies the source arrangement."""
    return "device"


@pytest.mark.parametrize(
    ("battery_note_source", "source_template_entry"),
    [
        pytest.param(
            "device",
            PERCENTAGE_TEMPLATE,
            id="device",
        ),
        pytest.param(
            "device",
            "{% set v = states(battery_notes_source_entity('sensor', 'battery', '%')) %}{{ v | float if is_number(v) else 'unknown' }}",
            id="set-variable",
        ),
        pytest.param(
            "device",
            "{{ states(battery_notes_source_entity \n ('sensor', \n 'battery', '%',)) }}",
            id="multiline-and-trailing-comma",
        ),
        pytest.param(
            "device",
            r"{{ states(battery_notes_source_entity('sensor', 'bat\x74ery')) }}",
            id="escaped-argument",
        ),
        pytest.param(
            "entity",
            "{{ states(battery_notes_source_entity('SeNsOr', 'BaTtErY', 'PeRcEnTaGe')) }}",
            id="entity-mixed-case",
        ),
        pytest.param(
            "standalone-entity",
            '{{ state_attr(battery_notes_source_entity("sensor", "battery"), \'unit_of_measurement\') == \'%\' and states(battery_notes_source_entity("SENSOR", "BATTERY", "percentage")) }}',
            id="standalone-multiple-calls",
        ),
    ],
    indirect=["source_template_entry"],
)
async def test_source_template_updates(
    hass: HomeAssistant,
    source_template_entry: MockConfigEntry,
    battery_note_sensor: er.RegistryEntry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Resolve all note types without matching the generated Battery+ entity."""
    subentry = next(iter(source_template_entry.subentries.values()))
    template = subentry.data[CONF_ADVANCED_SETTINGS][CONF_BATTERY_PERCENTAGE_TEMPLATE]
    assert TemplateSelector()(template) == template
    await setup_integration(hass, source_template_entry)
    entity_id = _template_entity_id(source_template_entry, entity_registry)
    assert hass.states.get(entity_id).state == "55.0"

    freezer.tick(timedelta(hours=1))
    hass.states.async_set(
        battery_note_sensor.entity_id,
        "25",
        {
            EntityStateAttribute.DEVICE_CLASS: SensorDeviceClass.BATTERY,
            EntityStateAttribute.UNIT_OF_MEASUREMENT: PERCENTAGE,
        },
    )
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == "25.0"
    assert (
        subentry.data[CONF_ADVANCED_SETTINGS][CONF_BATTERY_PERCENTAGE_TEMPLATE]
        == template
    )


@pytest.mark.parametrize("battery_note_source", ["entity"])
async def test_source_template_rename_and_disable(
    hass: HomeAssistant,
    source_template_entry: MockConfigEntry,
    battery_note_sensor: er.RegistryEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Rebind a renamed source and recover when it is enabled again."""
    await setup_integration(hass, source_template_entry)
    entity_id = _template_entity_id(source_template_entry, entity_registry)
    source = entity_registry.async_update_entity(
        battery_note_sensor.entity_id, new_entity_id="sensor.renamed_battery"
    )
    hass.states.async_set(
        source.entity_id, "20", {EntityStateAttribute.UNIT_OF_MEASUREMENT: PERCENTAGE}
    )
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == "20.0"

    entity_registry.async_update_entity(
        source.entity_id, disabled_by=er.RegistryEntryDisabler.USER
    )
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == STATE_UNAVAILABLE

    entity_registry.async_update_entity(
        source.entity_id, disabled_by=None, hidden_by=er.RegistryEntryHider.USER
    )
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == "20.0"


@pytest.mark.parametrize(
    ("source_template_entry", "expected_state"),
    [
        pytest.param(
            {
                CONF_BATTERY_PERCENTAGE_TEMPLATE: PERCENTAGE_TEMPLATE,
                CONF_RETAIN_STATE: False,
            },
            STATE_UNAVAILABLE,
            id="unavailable",
        ),
        pytest.param(
            {
                CONF_BATTERY_PERCENTAGE_TEMPLATE: PERCENTAGE_TEMPLATE,
                CONF_RETAIN_STATE: True,
            },
            "55.0",
            id="retain-state",
        ),
    ],
    indirect=["source_template_entry"],
)
async def test_source_template_ambiguity_recovers(  # noqa: PLR0913
    hass: HomeAssistant,
    source_template_entry: MockConfigEntry,
    battery_note_device: dr.DeviceEntry,
    entity_registry: er.EntityRegistry,
    caplog: pytest.LogCaptureFixture,
    expected_state: str,
) -> None:
    """Reject multiple matches and recover when the extra candidate is removed."""
    await setup_integration(hass, source_template_entry)
    entity_id = _template_entity_id(source_template_entry, entity_registry)
    extra = entity_registry.async_get_or_create(
        Platform.SENSOR,
        "test",
        "extra_battery",
        device_id=battery_note_device.id,
        original_device_class=SensorDeviceClass.BATTERY,
        unit_of_measurement=PERCENTAGE,
    )
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == expected_state
    assert "Ambiguous source selector" in caplog.text

    entity_registry.async_remove(extra.entity_id)
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == "55.0"


@pytest.mark.parametrize(
    ("source_template_entry", "message"),
    [
        pytest.param(
            "{{ states(battery_notes_source_entity('sensor', 'battery', 'V')) }}",
            "No entity matches",
            id="wrong-unit",
        ),
        pytest.param(
            "{{ states(battery_notes_source_entity('binary_sensor', 'battery')) }}",
            "No entity matches",
            id="wrong-domain",
        ),
        pytest.param(
            "{{ states(battery_notes_source_entity('switch', 'battery')) }}",
            "Invalid source selector",
            id="invalid-domain",
        ),
        pytest.param(
            "{{ states(battery_notes_source_entity('sensor', 'battery', '')) }}",
            "Invalid source selector",
            id="empty-unit",
        ),
        pytest.param(
            "{{ states(battery_notes_source_entity('sensor', 'invalid/class')) }}",
            "Invalid source selector",
            id="invalid-device-class",
        ),
        pytest.param(
            "{{ states(battery_notes_source_entity('sensor', 'voltage', 'V', 'extra')) }}",
            "requires two or three literal string arguments",
            id="extra-arguments",
        ),
        pytest.param(
            "{{ states(battery_notes_source_entity('sensor')) }}",
            "requires two or three literal string arguments",
            id="missing-argument",
        ),
        pytest.param(
            "{{ states(battery_notes_source_entity()) }}",
            "requires two or three literal string arguments",
            id="no-arguments",
        ),
        pytest.param(
            "{{ states(battery_notes_source_entity('sensor', 42)) }}",
            "requires two or three literal string arguments",
            id="non-string-argument",
        ),
        pytest.param(
            "{% set domain = 'sensor' %}{{ states(battery_notes_source_entity(domain, 'battery')) }}",
            "requires two or three literal string arguments",
            id="variable-argument",
        ),
        pytest.param(
            "{{ states(battery_notes_source_entity('sensor', 'bat' ~ 'tery')) }}",
            "requires two or three literal string arguments",
            id="expression-argument",
        ),
        pytest.param(
            "{{ states(battery_notes_source_entity('sensor', device_class='battery')) }}",
            "requires two or three literal string arguments",
            id="keyword-argument",
        ),
        pytest.param(
            "{{ states(battery_notes_source_entity(*['sensor', 'battery'])) }}",
            "requires two or three literal string arguments",
            id="unpacked-arguments",
        ),
        pytest.param(
            "{{ states(battery_notes_source_entity('sensor', 'battery', **{})) }}",
            "requires two or three literal string arguments",
            id="unpacked-keywords",
        ),
    ],
    indirect=["source_template_entry"],
)
async def test_source_template_errors(
    hass: HomeAssistant,
    source_template_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    caplog: pytest.LogCaptureFixture,
    message: str,
) -> None:
    """Resolution failures make the template unavailable with a specific error."""
    await setup_integration(hass, source_template_entry)
    entity_id = _template_entity_id(source_template_entry, entity_registry)
    assert hass.states.get(entity_id).state == STATE_UNAVAILABLE
    assert message in caplog.text


@pytest.mark.parametrize(
    "source_template_entry",
    [VOLTAGE_TEMPLATE],
    indirect=True,
)
async def test_source_template_late_metadata(
    hass: HomeAssistant,
    source_template_entry: MockConfigEntry,
    battery_note_device: dr.DeviceEntry,
    entity_registry: er.EntityRegistry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Retry missing matches as entities and their live metadata arrive."""
    await setup_integration(hass, source_template_entry)
    entity_id = _template_entity_id(source_template_entry, entity_registry)
    assert hass.states.get(entity_id).state == STATE_UNAVAILABLE

    voltage = entity_registry.async_get_or_create(
        Platform.SENSOR,
        "test",
        "battery_voltage",
        device_id=battery_note_device.id,
    )
    hass.states.async_set(
        voltage.entity_id,
        "2.4",
        {
            EntityStateAttribute.DEVICE_CLASS: SensorDeviceClass.VOLTAGE,
            EntityStateAttribute.UNIT_OF_MEASUREMENT: "mV",
        },
    )
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == STATE_UNAVAILABLE

    hass.states.async_set(
        voltage.entity_id,
        "2.4",
        {
            EntityStateAttribute.DEVICE_CLASS: SensorDeviceClass.VOLTAGE,
            EntityStateAttribute.UNIT_OF_MEASUREMENT: "V",
        },
    )
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == "80.0"

    hass.states.async_set(
        voltage.entity_id,
        "2400",
        {
            EntityStateAttribute.DEVICE_CLASS: SensorDeviceClass.VOLTAGE,
            EntityStateAttribute.UNIT_OF_MEASUREMENT: "mV",
        },
    )
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == STATE_UNAVAILABLE
    assert not [record for record in caplog.records if record.exc_info]


@pytest.mark.parametrize("battery_note_source", ["entity"])
@pytest.mark.parametrize(
    "source_template_entry",
    [VOLTAGE_TEMPLATE],
    indirect=True,
)
async def test_source_template_device_reassociation(  # noqa: PLR0913
    hass: HomeAssistant,
    source_template_entry: MockConfigEntry,
    battery_note_device: dr.DeviceEntry,
    battery_note_sensor: er.RegistryEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Follow the source entity's current device instead of the saved device ID."""
    other_device = device_registry.async_get_or_create(
        config_entry_id=battery_note_device.config_entry_id,
        identifiers={("test", "other-device")},
    )
    for device, value in ((battery_note_device, "3"), (other_device, "2.4")):
        voltage = entity_registry.async_get_or_create(
            Platform.SENSOR,
            "test",
            f"voltage-{device.id}",
            device_id=device.id,
            original_device_class=SensorDeviceClass.VOLTAGE,
            unit_of_measurement="V",
        )
        hass.states.async_set(voltage.entity_id, value)
    await setup_integration(hass, source_template_entry)
    entity_id = _template_entity_id(source_template_entry, entity_registry)
    assert hass.states.get(entity_id).state == "100.0"

    entity_registry.async_update_entity(
        battery_note_sensor.entity_id, device_id=other_device.id
    )
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == "80.0"

    entity_registry.async_update_entity(battery_note_sensor.entity_id, device_id=None)
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == STATE_UNAVAILABLE


@pytest.mark.parametrize("battery_note_source", ["entity"])
async def test_source_template_entity_rename(
    hass: HomeAssistant,
    source_template_entry: MockConfigEntry,
    battery_note_sensor: er.RegistryEntry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Keep source resolution active when the Battery Plus entity is renamed."""
    await setup_integration(hass, source_template_entry)
    entity_id = _template_entity_id(source_template_entry, entity_registry)
    source = entity_registry.async_update_entity(
        battery_note_sensor.entity_id, new_entity_id="sensor.renamed_source"
    )
    hass.states.async_set(
        source.entity_id, "55", {EntityStateAttribute.UNIT_OF_MEASUREMENT: PERCENTAGE}
    )
    await hass.async_block_till_done()
    entity_registry.async_update_entity(
        entity_id, new_entity_id="sensor.renamed_battery_plus"
    )
    await hass.async_block_till_done()
    freezer.tick(timedelta(hours=1))
    hass.states.async_set(
        source.entity_id, "30", {EntityStateAttribute.UNIT_OF_MEASUREMENT: PERCENTAGE}
    )
    await hass.async_block_till_done()
    assert hass.states.get("sensor.renamed_battery_plus").state == "30.0"


@pytest.mark.parametrize(
    ("source_template_entry", "platform_and_suffix", "expected_states"),
    [
        pytest.param(
            '{{ states("sensor.door_battery") | float '
            '- (10 if this.entity_id.endswith("_first") else 0) }}',
            (Platform.SENSOR, "battery_plus"),
            ("55.0", "45.0", "55.0", "40.0"),
            id="percentage-template",
        ),
        pytest.param(
            {
                CONF_BATTERY_LOW_TEMPLATE: (
                    '{{ states(battery_notes_source_entity("sensor", "battery")) | float '
                    '< (60 if this.entity_id.endswith("_first") else 50) }}'
                )
            },
            (Platform.BINARY_SENSOR, "battery_low"),
            (STATE_OFF, STATE_ON, STATE_OFF, STATE_ON),
            id="low-template-with-source-resolution",
        ),
    ],
    indirect=["source_template_entry"],
)
async def test_template_this_after_repeated_renames(
    hass: HomeAssistant,
    source_template_entry: MockConfigEntry,
    battery_note_sensor: er.RegistryEntry,
    platform_and_suffix: tuple[Platform, str],
    expected_states: tuple[str, str, str, str],
) -> None:
    """Rebind this on every rename and release the replacement tracker on unload."""
    await setup_integration(hass, source_template_entry)
    entity_registry = er.async_get(hass)
    platform, suffix = platform_and_suffix
    entity_id = _template_entity_id(
        source_template_entry, entity_registry, platform, suffix
    )
    entity_platform = next(
        item for item in async_get_platforms(hass, DOMAIN) if entity_id in item.entities
    )
    on_remove = Mock()
    entity_platform.entities[entity_id].async_on_remove(on_remove)
    initial, first, second, updated = expected_states
    assert hass.states.get(entity_id).state == initial

    for name, state in (("first", first), ("second", second)):
        new_id = f"{platform}.renamed_{name}"
        entity_registry.async_update_entity(entity_id, new_entity_id=new_id)
        await hass.async_block_till_done()
        assert hass.states.get(entity_id) is None
        assert hass.states.get(new_id).state == state
        entity_id = new_id

    on_remove.assert_not_called()
    source_state = hass.states.get(battery_note_sensor.entity_id)
    assert source_state is not None
    hass.states.async_set(battery_note_sensor.entity_id, "40", source_state.attributes)
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == updated

    assert await hass.config_entries.async_unload(source_template_entry.entry_id)
    on_remove.assert_called_once()
    hass.states.async_set(battery_note_sensor.entity_id, "65", source_state.attributes)
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == STATE_UNAVAILABLE


@pytest.mark.parametrize("battery_note_source", ["entity"])
@pytest.mark.parametrize(
    "source_template_entry",
    [
        {
            CONF_BATTERY_LOW_TEMPLATE: '{{ states(battery_notes_source_entity("BiNaRy_SeNsOr", "BaTtErY")) }}'
        }
    ],
    indirect=True,
)
async def test_binary_source_template(
    hass: HomeAssistant,
    source_template_entry: MockConfigEntry,
    battery_note_device: dr.DeviceEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Preserve binary low semantics and unavailable states."""
    source = entity_registry.async_get_or_create(
        Platform.BINARY_SENSOR,
        "test",
        "battery_low",
        device_id=battery_note_device.id,
        original_device_class=BinarySensorDeviceClass.BATTERY,
    )
    hass.states.async_set(source.entity_id, STATE_ON)
    await setup_integration(hass, source_template_entry)
    entity_id = _template_entity_id(
        source_template_entry, entity_registry, Platform.BINARY_SENSOR, "battery_low"
    )
    assert hass.states.get(entity_id).state == STATE_ON

    hass.states.async_set(source.entity_id, STATE_UNAVAILABLE)
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == STATE_UNAVAILABLE

    hass.states.async_set(source.entity_id, STATE_OFF)
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == STATE_OFF


async def test_source_template_unload(
    hass: HomeAssistant,
    source_template_entry: MockConfigEntry,
    battery_note_sensor: er.RegistryEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Stop template and source-resolution listeners on unload."""
    await setup_integration(hass, source_template_entry)
    coordinator = next(
        iter(source_template_entry.runtime_data.subentry_coordinators.values())
    )
    assert float(coordinator.current_battery_level) == 55
    assert await hass.config_entries.async_unload(source_template_entry.entry_id)
    await hass.async_block_till_done()

    entity_registry.async_update_entity(
        battery_note_sensor.entity_id, new_entity_id="sensor.removed_note_source"
    )
    hass.states.async_set(
        "sensor.removed_note_source",
        "5",
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: PERCENTAGE},
    )
    await hass.async_block_till_done()
    assert float(coordinator.current_battery_level) == 55


@pytest.mark.parametrize(
    "source_template_entry",
    [
        pytest.param(
            "{# battery_notes_source_entity('sensor', 'voltage', 'V') #}{{ 55 }}",
            id="comment-only",
        ),
        pytest.param(
            "{% set example = \"battery_notes_source_entity('sensor', 'voltage', 'V')\" %}{{ 55 }}",
            id="quoted-call",
        ),
        pytest.param(
            "{% set example = '[[source::sensor|voltage|V]]' %}{{ 55 }}",
            id="old-placeholder-is-literal",
        ),
        pytest.param(
            "{% macro battery_notes_source_entity(domain, device_class) %}55{% endmacro %}{{ 55 }}",
            id="macro-declaration",
        ),
        pytest.param(
            '{# {{ states(battery_notes_source_entity("sensor", "voltage", "V")) }} #}{% set example %}{% raw %}battery_notes_source_entity("sensor", "voltage", "V"){% endraw %} battery_notes_source_entity("sensor", "voltage", "V"){% endset %}{{ states(battery_notes_source_entity("sensor", "battery", "%")) }}',
            id="comments-raw-and-text",
        ),
        pytest.param(
            '{# battery_notes_source_entity("sensor", "battery", "%") #}\r\n  {%- set example = 1 -%}\r\n{{ states(battery_notes_source_entity("sensor", "battery", "%")) }}\r\n',
            id="whitespace-control",
        ),
    ],
    indirect=True,
)
async def test_source_template_ignores_inactive_content(
    hass: HomeAssistant,
    source_template_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Only active Jinja source calls participate in source resolution."""
    await setup_integration(hass, source_template_entry)
    entity_id = _template_entity_id(source_template_entry, entity_registry)
    assert hass.states.get(entity_id).state == "55.0"
    assert "Unable to resolve source template" not in caplog.text


@pytest.mark.parametrize(
    ("source_template_entry", "source_template_voltage"),
    [
        pytest.param(
            '{{ states(battery_notes_source_entity("sensor", "voltage", "V")) | float * 10 }}',
            "v",
            id="lowercase-source",
        ),
        pytest.param(
            '{{ states(battery_notes_source_entity("sensor", "voltage", "MV")) | float * 10 }}',
            "mV",
            id="uppercase-selector",
        ),
    ],
    indirect=True,
)
@pytest.mark.usefixtures("source_template_voltage")
async def test_source_template_unit_case(
    hass: HomeAssistant,
    source_template_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Match units regardless of case on either side of the comparison."""
    await setup_integration(hass, source_template_entry)
    entity_id = _template_entity_id(source_template_entry, entity_registry)
    assert hass.states.get(entity_id).state == "24.0"


@pytest.mark.parametrize(
    ("source_template_entry", "device_class", "unit"),
    [
        pytest.param(
            '{{ states(battery_notes_source_entity("SENSOR", "PM25")) }}',
            SensorDeviceClass.PM25,
            None,
            id="device-class-digits",
        ),
        pytest.param(
            '{{ states(battery_notes_source_entity("sensor", "speed", "m/s")) }}',
            SensorDeviceClass.SPEED,
            UnitOfSpeed.METERS_PER_SECOND,
            id="unit-containing-slash",
        ),
    ],
    indirect=["source_template_entry"],
)
async def test_source_template_additional_device_classes(  # noqa: PLR0913
    hass: HomeAssistant,
    source_template_entry: MockConfigEntry,
    battery_note_device: dr.DeviceEntry,
    entity_registry: er.EntityRegistry,
    device_class: SensorDeviceClass,
    unit: str | None,
) -> None:
    """Match other device classes, preserving units that contain a slash."""
    source = entity_registry.async_get_or_create(
        Platform.SENSOR,
        "test",
        "additional_source",
        device_id=battery_note_device.id,
        original_device_class=device_class,
        unit_of_measurement=unit,
    )
    entity_registry.async_update_entity(
        source.entity_id, device_class=device_class.value.title()
    )
    hass.states.async_set(source.entity_id, "25")
    await setup_integration(hass, source_template_entry)
    entity_id = _template_entity_id(source_template_entry, entity_registry)
    assert hass.states.get(entity_id).state == "25.0"


@pytest.mark.parametrize(
    "source_template_entry",
    [
        '{{ states(battery_notes_source_entity("sensor", "voltage", "V")) | float / 3 * 100 + now().minute }}'
    ],
    indirect=True,
)
async def test_source_template_rebind_timer_cleanup(  # noqa: PLR0913
    hass: HomeAssistant,
    source_template_entry: MockConfigEntry,
    source_template_voltage: er.RegistryEntry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Avoid stale errors, false transitions, and revived timers during rebinding."""
    freezer.move_to("2026-01-01T12:00:00+00:00")
    await setup_integration(hass, source_template_entry)
    entity_id = _template_entity_id(source_template_entry, entity_registry)
    assert hass.states.get(entity_id).state == "80.0"
    increased = async_capture_events(hass, EVENT_BATTERY_INCREASED)
    thresholds = async_capture_events(hass, EVENT_BATTERY_THRESHOLD)

    hass.states.async_set(
        source_template_voltage.entity_id,
        "2400",
        {
            EntityStateAttribute.DEVICE_CLASS: SensorDeviceClass.VOLTAGE,
            EntityStateAttribute.UNIT_OF_MEASUREMENT: "mV",
        },
    )
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == STATE_UNAVAILABLE
    assert increased == []
    assert thresholds == []

    freezer.tick(timedelta(minutes=1))
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == STATE_UNAVAILABLE

    hass.states.async_set(
        source_template_voltage.entity_id,
        "2.4",
        {
            EntityStateAttribute.DEVICE_CLASS: SensorDeviceClass.VOLTAGE,
            EntityStateAttribute.UNIT_OF_MEASUREMENT: "V",
        },
    )
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == "81.0"
    assert await hass.config_entries.async_unload(source_template_entry.entry_id)
    await hass.async_block_till_done()
    freezer.tick(timedelta(minutes=1))
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()
    assert not [record for record in caplog.records if record.exc_info]
    assert not [
        record
        for record in caplog.records
        if record.levelno >= ERROR and record.name.startswith("homeassistant")
    ]


@pytest.mark.parametrize(
    "source_template_entry",
    [VOLTAGE_TEMPLATE],
    indirect=True,
)
@pytest.mark.usefixtures("delayed_source_template_refresh")
async def test_source_template_pending_refresh_unload(
    hass: HomeAssistant,
    source_template_entry: MockConfigEntry,
    source_template_voltage: er.RegistryEntry,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Cancel a pending refresh without allowing an old tracker to update state."""
    await setup_integration(hass, source_template_entry)
    coordinator = next(
        iter(source_template_entry.runtime_data.subentry_coordinators.values())
    )
    assert float(coordinator.current_battery_level) == 80
    hass.states.async_set(
        source_template_voltage.entity_id,
        "2400",
        {
            EntityStateAttribute.DEVICE_CLASS: SensorDeviceClass.VOLTAGE,
            EntityStateAttribute.UNIT_OF_MEASUREMENT: "mV",
        },
    )
    await hass.async_block_till_done()
    assert float(coordinator.current_battery_level) == 80
    assert await hass.config_entries.async_unload(source_template_entry.entry_id)
    await hass.async_block_till_done()
    freezer.tick(timedelta(minutes=2))
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()
    assert float(coordinator.current_battery_level) == 80
    assert not [record for record in caplog.records if record.exc_info]


@pytest.mark.parametrize(
    "source_template_entry",
    [VOLTAGE_TEMPLATE],
    indirect=True,
)
@pytest.mark.usefixtures("delayed_source_template_refresh")
async def test_source_template_coalesced_refresh(  # noqa: PLR0913
    hass: HomeAssistant,
    source_template_entry: MockConfigEntry,
    source_template_voltage: er.RegistryEntry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Apply the latest reading when metadata recovers before a pending refresh."""
    await setup_integration(hass, source_template_entry)
    entity_id = _template_entity_id(source_template_entry, entity_registry)
    assert hass.states.get(entity_id).state == "80.0"
    increased = async_capture_events(hass, EVENT_BATTERY_INCREASED)

    hass.states.async_set(
        source_template_voltage.entity_id,
        "2400",
        {
            EntityStateAttribute.DEVICE_CLASS: SensorDeviceClass.VOLTAGE,
            EntityStateAttribute.UNIT_OF_MEASUREMENT: "mV",
        },
    )
    await hass.async_block_till_done()
    hass.states.async_set(
        source_template_voltage.entity_id,
        "2.1",
        {
            EntityStateAttribute.DEVICE_CLASS: SensorDeviceClass.VOLTAGE,
            EntityStateAttribute.UNIT_OF_MEASUREMENT: "V",
        },
    )
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == "80.0"

    freezer.tick(timedelta(minutes=2))
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == "70.0"
    assert increased == []
    assert not [record for record in caplog.records if record.exc_info]
