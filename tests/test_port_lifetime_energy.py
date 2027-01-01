"""Per-port lifetime energy defaults and one-time registry upgrade."""

from dataclasses import replace
from types import SimpleNamespace

import pytest
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.hoymiles_wifi import async_migrate_entry
from custom_components.hoymiles_wifi.config_flow import HoymilesInverterConfigFlowHandler
from custom_components.hoymiles_wifi.const import CONF_DTU_SERIAL_NUMBER, DOMAIN
from custom_components.hoymiles_wifi.sensor import (
    HOYMILES_SENSORS,
    HoymilesEnergySensorEntity,
)


@pytest.mark.parametrize("field, enabled", [("energy_total", False), ("energy_daily", True)])
def test_port_energy_defaults(field, enabled):
    """New entities retain their IDs and only daily energy starts enabled."""
    description = next(
        d for d in HOYMILES_SENSORS if d.key == f"pv_data[<pv_count>].{field}"
    )
    entity = HoymilesEnergySensorEntity(
        SimpleNamespace(entry_id="test", data={CONF_DTU_SERIAL_NUMBER: "4121a01953c8"}),
        replace(
            description, key=f"pv_data[0].{field}", serial_number="1421a01a4a58",
            port_number=1,
        ),
        SimpleNamespace(data=None),
    )
    assert entity.entity_registry_enabled_default is enabled
    assert entity.unique_id == f"hoymiles_test_1421a01a4a58_port_1_pv_data.{field}"


@pytest.mark.parametrize("version", [9, 10])
async def test_migrate_port_energy_once(hass, version):
    """Keep ownership, custom IDs, previous user disables and later opt-ins."""
    entry = MockConfigEntry(
        domain=DOMAIN, entry_id="test", version=version, minor_version=1,
        data={CONF_DTU_SERIAL_NUMBER: "4121a01953c8"},
    )
    other = MockConfigEntry(domain=DOMAIN, entry_id="other")
    entry.add_to_hass(hass)
    other.add_to_hass(hass)
    registry = er.async_get(hass)
    tail = "1421a01a4a58_port_1_pv_data.energy_total"

    def register(suffix, owner=entry, domain="sensor", platform=DOMAIN, **kwargs):
        return registry.async_get_or_create(
            domain, platform, f"hoymiles_{owner.entry_id}_{suffix}",
            config_entry=owner, **kwargs,
        )

    lifetime = register(tail, suggested_object_id="custom_panel_counter")
    legacy = register("pv_data[7].energy_total")
    preserved = [
        register(tail.replace("energy_total", "energy_daily")),
        register(tail.replace("pv_data", "meter_data")),
        register(tail, owner=other),
        register(tail, domain="binary_sensor"),
        register(tail, platform="other"),
        register(tail.replace("port_1", "port_2"), disabled_by=er.RegistryEntryDisabler.USER),
    ]

    assert await async_migrate_entry(hass, entry)
    assert entry.version == HoymilesInverterConfigFlowHandler.VERSION
    assert entry.minor_version == HoymilesInverterConfigFlowHandler.MINOR_VERSION
    for counter in (lifetime, legacy):
        updated = registry.async_get(counter.entity_id)
        assert updated.id == counter.id
        assert updated.disabled_by == er.RegistryEntryDisabler.INTEGRATION
    for original in preserved:
        assert registry.async_get(original.entity_id) == original

    registry.async_update_entity(lifetime.entity_id, disabled_by=None)
    assert await async_migrate_entry(hass, entry)
    assert registry.async_get(lifetime.entity_id).disabled_by is None
