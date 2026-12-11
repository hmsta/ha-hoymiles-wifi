"""Regression tests for device-targeted Hoymiles services."""

from types import SimpleNamespace
from unittest.mock import MagicMock

from homeassistant.helpers import device_registry as dr
from hoymiles_wifi.dtu import DTU
from hoymiles_wifi.hoymiles import BMSWorkingMode
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.hoymiles_wifi.const import CONF_DTU_SERIAL_NUMBER, DOMAIN, HASS_DTU
from custom_components.hoymiles_wifi.services import async_handle_set_bms_mode


async def test_set_bms_mode_uses_target_devices_config_entry(hass):
    """Resolve the DTU for the selected inverter's device registry entry."""
    entry = MockConfigEntry(domain=DOMAIN)
    entry.add_to_hass(hass)
    registry = dr.async_get(hass)
    device = registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, "116100000001")},
        serial_number="116100000001",
    )
    dtu = MagicMock(spec=DTU)
    hass.data[DOMAIN] = {
        entry.entry_id: {HASS_DTU: dtu, CONF_DTU_SERIAL_NUMBER: "414100000001"}
    }
    service_call = SimpleNamespace(
        hass=hass,
        data={
            "device_id": [device.id],
            "bms_mode": "forced_charging",
            "rev_soc": 20,
            "max_power": 100,
        },
    )

    await async_handle_set_bms_mode(service_call)

    dtu.async_set_energy_storage_working_mode.assert_awaited_once_with(
        dtu_serial_number=414100000001,
        inverter_serial_number=116100000001,
        bms_working_mode=BMSWorkingMode.FORCED_CHARGING,
        rev_soc=20,
        time_settings=None,
        max_power=100,
        peak_soc=None,
        peak_meter_power=None,
        time_periods=None,
    )
