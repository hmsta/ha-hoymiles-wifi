"""Inverter reactive power defaults and one-time registry upgrade."""

import pytest
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.hoymiles_wifi import async_migrate_entry
from custom_components.hoymiles_wifi.const import DOMAIN
from custom_components.hoymiles_wifi.sensor import HOYMILES_SENSORS


@pytest.mark.parametrize("group", ["sgs_data", "tgs_data"])
def test_inverter_power_defaults(group):
    """Keep active power and power factor enabled on new inverters."""
    defaults = {
        d.key.split("].")[1]: d.entity_registry_enabled_default
        for d in HOYMILES_SENSORS
        if d.key.startswith(f"{group}[")
    }
    assert not defaults["reactive_power"]
    assert defaults["active_power"]
    assert defaults["power_factor"]


@pytest.mark.parametrize("minor_version", [1, 2])
async def test_reactive_power_upgrade(hass, minor_version):
    """Disable only owned reactive power and keep subsequent user opt-ins."""
    entry = MockConfigEntry(
        domain=DOMAIN, entry_id="test", version=10, minor_version=minor_version
    )
    other = MockConfigEntry(domain=DOMAIN, entry_id="other")
    entry.add_to_hass(hass)
    other.add_to_hass(hass)
    registry = er.async_get(hass)

    def register(tail, owner=entry, **kwargs):
        return registry.async_get_or_create(
            "sensor", DOMAIN, f"hoymiles_{owner.entry_id}_{tail}",
            config_entry=owner, **kwargs,
        )

    single = "1421a01a4d99_sgs_data.reactive_power"
    reactive = [
        register(single, suggested_object_id="custom_reactive_power"),
        register("1421a01a4d98_tgs_data.reactive_power"),
        register("sgs_data[0].reactive_power"),
        register("tgs_data[1].reactive_power"),
    ]
    preserved = [
        register(single, owner=other),
        register("1421a01a4d99_sgs_data.active_power"),
        register("1421a01a4d99_sgs_data.power_factor"),
        register("1421a01a4d99_meter_data.reactive_power"),
        register("1421a01a4d99_phase_a_grid.phases.reactive_power"),
        register("sgs_data[2].reactive_power", disabled_by=er.RegistryEntryDisabler.USER),
    ]
    lifetime = register("1421a01a4d99_port_1_pv_data.energy_total")

    assert await async_migrate_entry(hass, entry)
    assert (entry.version, entry.minor_version) >= (10, 3)
    for sensor in reactive:
        updated = registry.async_get(sensor.entity_id)
        assert updated.id == sensor.id
        assert updated.disabled_by == er.RegistryEntryDisabler.INTEGRATION
    for sensor in preserved:
        assert registry.async_get(sensor.entity_id) == sensor
    # A lifetime counter re-enabled after 10.2 must stay enabled.
    assert registry.async_get(lifetime.entity_id).disabled == (minor_version < 2)

    registry.async_update_entity(reactive[0].entity_id, disabled_by=None)
    assert await async_migrate_entry(hass, entry)
    assert not registry.async_get(reactive[0].entity_id).disabled
