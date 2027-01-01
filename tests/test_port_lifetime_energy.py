"""Per-port lifetime energy defaults and existing registry settings."""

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


@pytest.mark.parametrize("field", ["energy_total", "energy_daily"])
def test_port_energy_defaults(field):
    """Daily and lifetime counters start enabled with their original IDs."""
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
    assert entity.entity_registry_enabled_default
    assert entity.unique_id == f"hoymiles_test_1421a01a4a58_port_1_pv_data.{field}"


@pytest.mark.parametrize("version, minor", [(9, 1), (10, 1), (10, 2), (10, 3)])
async def test_upgrade_preserves_port_energy_settings(hass, version, minor):
    """Leave all existing lifetime counters as their owners configured them."""
    entry = MockConfigEntry(
        domain=DOMAIN, entry_id="test", version=version, minor_version=minor,
        data={CONF_DTU_SERIAL_NUMBER: "4121a01953c8"},
    )
    entry.add_to_hass(hass)
    registry = er.async_get(hass)

    def register(suffix, disabled_by=None):
        return registry.async_get_or_create(
            "sensor", DOMAIN, f"hoymiles_{entry.entry_id}_{suffix}",
            config_entry=entry, disabled_by=disabled_by,
        )

    counters = [
        register("1421a01a4a58_port_1_pv_data.energy_total"),
        register("1421a01a4a58_port_2_pv_data.energy_total", er.RegistryEntryDisabler.USER),
        register("1421a01a4a58_port_3_pv_data.energy_total", er.RegistryEntryDisabler.INTEGRATION),
        register("pv_data[7].energy_total"),
        register("pv_data[8].energy_total", er.RegistryEntryDisabler.INTEGRATION),
    ]

    assert await async_migrate_entry(hass, entry)
    assert entry.version == HoymilesInverterConfigFlowHandler.VERSION
    assert entry.minor_version == HoymilesInverterConfigFlowHandler.MINOR_VERSION
    for counter in counters:
        assert registry.async_get(counter.entity_id) == counter
