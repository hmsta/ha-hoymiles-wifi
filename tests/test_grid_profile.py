"""App Information paging and serial-based inverter diagnostics."""

from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock

from homeassistant.helpers.update_coordinator import UpdateFailed
from hoymiles_wifi.protobuf import APPInfomationData_pb2 as app
import pytest

from custom_components.hoymiles_wifi.const import CONF_DTU_SERIAL_NUMBER
from custom_components.hoymiles_wifi.coordinator import _async_complete_app_info
from custom_components.hoymiles_wifi.sensor import APP_INFO_SENSORS, HoymilesDataSensorEntity

DTU_SN = "412100001234"
MI = "1421a000abcd"


def inventory(page=0, pages=1, serial=MI):
    info = app.APPInfoDataReqDTO(
        dtu_serial_number=DTU_SN, current_package=page,
        package_number=pages, device_number=pages,
    )
    info.pv_info.add(
        pv_serial_number=int(serial, 16), pv_grid_profile_code=2816,
        pv_grid_profile=8192, pv_hw_version=256, pv_sw_version=10202,
    )
    return info


def sensor_for(data, key="grid_profile"):
    description = next(d for d in APP_INFO_SENSORS if d.translation_key == key)
    return HoymilesDataSensorEntity(
        SimpleNamespace(entry_id="test", data={CONF_DTU_SERIAL_NUMBER: DTU_SN}),
        replace(description, key=description.key.replace("<inverter_count>", "0"), serial_number=MI),
        SimpleNamespace(data=data, last_update_success=True),
    )


async def test_inventory_pages_and_serial_matching():
    first = inventory(0, 2, "1421a000aaaa")
    first.pv_info[0].pv_hw_version = 128
    first.pv_info[0].pv_sw_version = 10101
    first.dtu_info.dtu_rule_id = 21
    second = inventory(1, 2)
    second.pv_info[0].pv_grid_profile = 8194
    dtu = AsyncMock()
    dtu.async_app_information_data.return_value = first
    dtu.async_send_request.return_value = second
    result = await _async_complete_app_info(dtu, DTU_SN)
    command, request, response_type = dtu.async_send_request.await_args.args
    assert command.hex() == "a301" and request.current_package == 1
    assert response_type is app.APPInfoDataReqDTO
    assert result.dtu_info.dtu_rule_id == 21
    sensor = sensor_for(result)
    assert sensor.entity_id == f"sensor.inverter_{MI}_grid_profile"
    assert sensor.entity_description.entity_registry_enabled_default
    assert sensor.native_value == "2816 (2.0.2)"
    assert sensor.extra_state_attributes == {
        "profile_code": 2816, "profile_version": "2.0.2", "profile_version_raw": 8194,
    }
    for key in ("pv_hw_version", "pv_sw_version"):
        assert sensor_for(result, key).native_value == sensor_for(second, key).native_value
    result.pv_info[1].pv_grid_profile = 0
    sensor.update_state_value()
    assert sensor.native_value is None and sensor.extra_state_attributes is None
    del result.pv_info[1]
    assert sensor_for(result).native_value is None


@pytest.mark.parametrize("fault", ["missing", "repeated", "wrong_dtu", "duplicate", "count"])
async def test_reject_inconsistent_inventory(fault):
    first = inventory(0, 2)
    part = inventory(1, 2, "1421a000aaaa")
    if fault == "missing":
        part = None
    elif fault == "repeated":
        part.current_package = 0
    elif fault == "wrong_dtu":
        part.dtu_serial_number = "412100005678"
    elif fault == "duplicate":
        part.pv_info[0].pv_serial_number = int(MI, 16)
    else:
        part.package_number = 3
    dtu = AsyncMock()
    dtu.async_app_information_data.return_value = first
    dtu.async_send_request.return_value = part
    with pytest.raises(UpdateFailed):
        await _async_complete_app_info(dtu, DTU_SN)
